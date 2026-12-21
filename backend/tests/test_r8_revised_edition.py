from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from scripts.r8_revised_edition import decisions, sha, validate_continuity, verify_steps


class RevisedEditionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = dict(novel_id="novel", accepted_chapters=[
            dict(manuscript_chapter_id=f"m{i}", content_sha256=f"original{i}", accepted_revision=1)
            for i in (1, 2)
        ])
        for i in (1, 2):
            self._record(i)

    def _record(self, i, **changes):
        def write(kind, value):
            path = self.root / f"ch{i}_{kind}.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            return sha(path)
        candidate = dict(run_id=f"run{i}", result_sha256="result", approved=True, content_sha256="new")
        decision = dict(novel_id="novel", scope="isolated_revision_review", independent_reader=False,
                        decision="approved in isolation", chapter_number=i, source_revision=1,
                        source_content_sha256=f"original{i}", result_sha256="result",
                        workflow_run_id=f"run{i}", candidate_sha256="new", sha256=write("record", candidate))
        decision.update(changes)
        write("accepted", dict(chapter=i, manuscript_id=f"m{i}", revision=2, candidate=candidate,
                               decision_sha256=write("decision", decision)))

    def test_preserves_order_of_acceptance_not_chapter_order(self):
        result = decisions(self.root, ["ch2", "ch1"], self.source)
        self.assertEqual(list(result), [2, 1])
        for prefixes in ([], ["ch2", "ch2"], ["../ch1"], ["ch1.json"], ["ch1", "/tmp/ch2"]):
            with self.subTest(prefixes=prefixes), self.assertRaises(RuntimeError):
                decisions(self.root, prefixes, self.source)

    def test_rejects_rebound_decisions_even_with_recomputed_digests(self):
        for field, other in (("source_revision", 2), ("chapter_number", True),
                             ("source_content_sha256", "original2"), ("result_sha256", "edited"),
                             ("independent_reader", True), ("candidate_sha256", "changed"),
                             ("workflow_run_id", "run2"), ("novel_id", "other"), ("decision", " ")):
            self._record(1, **{field: other})
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                decisions(self.root, ["ch1"], self.source)

    def test_rejects_modified_approval_or_candidate(self):
        for kind in ("decision", "record"):
            self._record(1)
            path = self.root / f"ch1_{kind}.json"
            path.write_bytes(path.read_bytes() + b" ")
            with self.subTest(kind=kind), self.assertRaises(RuntimeError):
                decisions(self.root, ["ch1"], self.source)

    def test_all_downstream_chapters_must_be_rechecked_on_one_snapshot(self):
        check = dict(status="pass", blockers=[], findings=[], checked_chapter_numbers=[2, 3, 4],
                     current_review_snapshot_token="final")
        validate_continuity(SimpleNamespace(**check), "final", 2, 4)
        for changes in (dict(status="blocked"), dict(findings=["a"]), dict(blockers=["b"]),
                        dict(checked_chapter_numbers=[2, 4]), dict(current_review_snapshot_token="previous")):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                validate_continuity(SimpleNamespace(**{**check, **changes}), "final", 2, 4)

    def test_model_identity_checked_on_each_step_including_review(self):
        stored = dict(stage="draft", provider="workflow_checkpoint", model="stored-content", success=True)
        review = dict(stage="review", provider="deepseek", model="deepseek-flash", success=True)
        def check(*steps):
            verify_steps(dict(result=dict(workflow_steps=list(steps))), "deepseek-flash")
        check(stored, review)
        for steps in ((), (stored,), ({**stored, "stage": "rewrite"}, review),
                      ({**review, "model": "other"},), ({**review, "success": False},),
                      ({**review, "success": "false"},), ({**review, "success": 1},),
                      (review, {**review, "provider": "other"})):
            with self.subTest(steps=steps), self.assertRaises(RuntimeError):
                check(*steps)
