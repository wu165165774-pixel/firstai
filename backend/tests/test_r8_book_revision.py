from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest

from app.book_review.branch_service import BookRevisionBranchService
from app.book_review.schemas import BookRevisionBranchCreateRequest
from app.book_review.service import BookReviewService
from app.manuscripts.schemas import ManuscriptAcceptRequest
from scripts.r8_book_revision import LENGTH, approved_snapshot, eligible_chapters, recheck, verify_recheck
from scripts.r8_blueprint_evidence import save_edition_evidence
from test_manuscripts import ManuscriptFixture


class BookReductionTests(ManuscriptFixture, unittest.TestCase):
    def test_authorized_recheck_uses_real_branch_actions_and_cannot_freeze_a_short_book(self):
        novel = self.project.novel_id
        for plan, content in ((self.chapter_one, "甲" * 1441), (self.chapter_two, "乙" * 1200)):
            row = self.import_run(self.create_workflow(chapter=plan, contents=[content]))
            self.service.accept_revision(novel, row.chapter.manuscript_chapter_id, row.imported_revisions[-1].revision,
                                         ManuscriptAcceptRequest(expected_manuscript_revision=row.chapter.revision))
        reviews = BookReviewService(self.novel_service, self.service, workflow_storage=self.workflow_storage)
        branches = BookRevisionBranchService(self.novel_service, self.service, reviews)
        report = reviews.review(novel)
        detail = SimpleNamespace(novel_id=novel, user_id=self.project.user_id, orchestration_id="test",
                                 revision=10, status="completed", error=None, total_chapters=2, accepted_chapters=2)
        journal = dict(novel_id=novel, user_id=self.project.user_id, orchestration_id="test",
                       source_project_revision=report.project_revision, orchestration_terminal={"revision": 10},
                       blueprint={"chapter_count": 2}, accepted_chapters=[{"chapter_number": n} for n in (1, 2)],
                       book_review=dict(status=report.status, snapshot_token=report.snapshot_token,
                                        accepted_word_count=report.summary.accepted_word_count,
                                        quality_vector=report.summary.quality_vector))
        self.assertEqual(eligible_chapters(journal, detail, report), [1])
        for key, value in (("status", "waiting_for_workflow"), ("accepted_chapters", 1), ("revision", 11)):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                eligible_chapters(journal, SimpleNamespace(**{**vars(detail), key: value}), report)
        with self.assertRaises(RuntimeError):
            eligible_chapters(journal, detail, report.model_copy(update={
                "findings": [report.findings[0].model_copy(update={"code": "unresolved_conflict"})],
            }))
        branch, _ = branches.create(novel, BookRevisionBranchCreateRequest(
            snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
            finding_ids=[f.finding_id for f in report.findings if f.code == LENGTH], idempotency_key="test-review",
        ))
        task, = branches.execution_plan(novel, branch.branch_id).tasks
        chapter = self.service.get_chapter(novel, task.manuscript_chapter_id)
        new = self.create_workflow(chapter=self.chapter_one, contents=["丙" * 1250],
                                   request_metadata=task.workflow_metadata, result_metadata=task.workflow_metadata)
        row = self.import_run(new, expected=chapter.chapter.revision)
        self.service.accept_revision(novel, task.manuscript_chapter_id, row.imported_revisions[-1].revision,
                                     ManuscriptAcceptRequest(expected_manuscript_revision=row.chapter.revision))
        journal["book_revision"] = dict(branch_id=branch.branch_id, tasks=[dict(chapter_number=1)])
        asyncio.run(recheck(journal, branches, lambda: None))
        batches = journal["revision_batches"]
        self.assertTrue(all(b["authorization_id"] and not b["manuscript_acceptance_performed"] for b in batches))
        self.assertIn("run_continuity_recheck", [a for b in batches for a in b["actions"]])
        self.assertIn("refresh_book_review", [a for b in batches for a in b["actions"]])
        self.assertEqual(reviews.review(novel).status, "pass")
        with self.assertRaisesRegex(RuntimeError, "quality or downstream"):
            verify_recheck(journal, branches)
        with self.assertRaises(RuntimeError):
            eligible_chapters(journal, detail, reviews.review(novel))

    def test_approval_is_for_one_immutable_candidate_snapshot(self):
        output = Path(self.temp.name) / "revision.json"
        journal = dict(schema_version=2, events=[], chapter_runs=[], exports={}, accepted_chapters=[],
                       idempotency_key="test", run_binding={}, run_binding_sha256=hashlib.sha256(b"{}").hexdigest(),
                       checkpoint_status="revision_candidates_ready",
                       book_revision={"tasks": [{"candidate": {"approved": True}}]})
        save_edition_evidence(output, journal, create_only=True)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        with self.assertRaises(RuntimeError):
            approved_snapshot(journal, journal, output, "a" * 64)
        self.assertEqual(approved_snapshot(journal, journal, output, digest), journal["book_revision"])
        journal["book_revision"]["tasks"][0]["candidate"]["approved"] = False
        with self.assertRaises(RuntimeError):
            approved_snapshot(journal, journal, output, digest)
