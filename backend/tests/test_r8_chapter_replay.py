from __future__ import annotations

import copy
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from scripts import r8_chapter_replay as replay


class ChapterReplayTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(
            checkpoint_status="terminal_blocked", terminal_error="chapter_attempt_limit_reached: chapter=2",
            accepted_chapters=[dict(chapter_number=1)], novel_id="n", user_id="u", orchestration_id="o",
            chapter_runs=[dict(chapter_number=2, workflow_run_id=f"run{i}", workflow_attempt=i,
                               quality_gate_passed=False) for i in (1, 2, 3)],
            workflow=dict(provider="deepseek", effective_model="deepseek-flash", max_chapter_attempts=3),
        )
        self.req = dict(
            user_id="u", novel_id="n", model="deepseek-flash", provider="deepseek",
            chapter_plan_id="cp", chapter_plan_revision=1,
            use_memory=False, critic_mode="deterministic", critic_provider=None, critic_model=None,
            auto_rewrite=True, require_all_issues_resolved=True, minimum_overall_score=80,
            minimum_dimension_score=70, max_revision_rounds=2, scene_retry_attempts=1,
            review_retry_attempts=1, metadata=dict(
                orchestration_id="o", orchestration_sequence_no=2,
                max_chapter_attempts=3, workflow_model="deepseek-flash", workflow_provider="deepseek",
                production_authorization=dict(production_mode="authorized_auto", authorization_id="old"),
            ),
        )

    def test_only_terminal_failure_after_contiguous_prefix(self):
        self.assertEqual(replay.failed_chapter(self.run), 2)
        for change in (dict(checkpoint_status="running"), dict(terminal_error="other"),
                       dict(accepted_chapters=[dict(chapter_number=2)]),
                       dict(chapter_runs=self.run["chapter_runs"][:1])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replay.failed_chapter({**self.run, **change})
        for key, value in (("quality_gate_passed", True), ("workflow_attempt", 2), ("workflow_run_id", "run2")):
            run = copy.deepcopy(self.run)
            run["chapter_runs"][0][key] = value
            with self.assertRaises(ValueError):
                replay.failed_chapter(run)

    def test_diagnostic_has_no_authority_to_accept_or_resume(self):
        original = copy.deepcopy(self.req)
        req = replay.diagnostic_request(self.req, self.run, 2, "deepseek-flash")
        self.assertEqual(req["metadata"]["production_authorization"], {"production_mode": "authorized_auto"})
        self.assertNotIn("orchestration_id", req["metadata"])
        self.assertNotIn("authorization_id", req["metadata"]["production_authorization"])
        self.assertEqual(original, self.req)
        self.assertEqual(req["minimum_overall_score"], 80)
        self.assertEqual(req["max_revision_rounds"], 2)

    def test_no_provider_switch_quality_bypass_extra_attempts_or_content_overrides(self):
        for patch in (dict(provider="other"), dict(model="other"), dict(use_memory=True),
                      dict(chapter_plan_revision=None), dict(chapter_plan_id=None),
                      dict(metadata={**self.req["metadata"], "workflow_model": "other"}),
                      dict(metadata={**self.req["metadata"], "workflow_provider": "other"}),
                      dict(user_id="another"), dict(critic_provider="other"), dict(critic_mode="llm"),
                      dict(require_all_issues_resolved=False), dict(minimum_overall_score=79),
                      dict(minimum_dimension_score=69), dict(max_revision_rounds=3),
                      dict(review_retry_attempts=2), dict(scene_retry_attempts=2),
                      dict(metadata={**self.req["metadata"], "reviewed_redraft": {}}),
                      dict(metadata={**self.req["metadata"], "orchestration_sequence_no": 3})):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                replay.diagnostic_request({**self.req, **patch}, self.run, 2, "deepseek-flash")
        with self.assertRaises(ValueError):
            replay.diagnostic_request(self.req, self.run, 2, "other")
        with self.assertRaises(ValueError):
            replay.diagnostic_request({**self.req, "metadata": {**self.req["metadata"], "orchestration_sequence_no": 3}},
                                      self.run, 3, "deepseek-flash")

    def test_grounding_rejects_drift_and_supports_chapters_without_numbered_sources(self):
        original = dict(chapter_number=2, story_state_through_chapter=1, chapter_plan_id="cp",
                        chapter_plan_revision=1, scene_plan_source_digest="scene", story_state_source_digest="state",
                        accepted_manuscript_revisions=[2], accepted_manuscript_chapter_ids=["m"],
                        source_project_revision=1, source_story_bible_revision=1,
                        story_arc_id="arc", story_arc_revision=1, novel_plan_revision=2)
        self.assertEqual(replay._grounding_binding(original, original, 2), original)
        cited = {**original, "accepted_dependency_sources": [{"content_sha256": "original"}]}
        self.assertEqual(replay._grounding_binding(cited, cited, 2), cited)
        for key in cited:
            with self.subTest(key=key), self.assertRaises(ValueError):
                replay._grounding_binding({**cited, key: "changed"}, cited, 2)
        with self.assertRaises(ValueError):
            replay._grounding_binding(original, cited, 2)
        with self.assertRaises(ValueError):
            replay._grounding_binding(cited, original, 2)
        with self.assertRaises(ValueError):
            replay._grounding_binding(original, original, 3)

    def test_disposable_snapshot_is_independent_and_never_overwrites_files(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = [Path(directory).resolve() / name for name in ("source.db", "copy.db")]
            with closing(sqlite3.connect(source)) as db:
                db.execute("CREATE TABLE accepted (text TEXT)")
                db.execute("INSERT INTO accepted VALUES ('first')")
                db.commit()
            original = source.read_bytes()
            self.assertEqual(len(replay._copy_db(source, target)), 64)
            with closing(sqlite3.connect(target)) as db:
                self.assertEqual(db.execute("SELECT * FROM accepted").fetchone(), ("first",))
                db.execute("UPDATE accepted SET text='second'")
                db.commit()
            for path in (target, source):
                with self.assertRaises(ValueError):
                    replay._copy_db(source, path)
            self.assertEqual(source.read_bytes(), original)


class ReplayCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_trace_rejects_model_drift_before_dispatch(self):
        manager = SimpleNamespace(execute=AsyncMock(return_value="ok"))
        trace = replay._ReplayAgents(manager, "deepseek-flash")
        context = dict(provider="deepseek", model="deepseek-flash", use_memory=False,
                       external_knowledge_base_ids=[], metadata=dict(workflow_stage="draft"),
                       messages=[], instruction="Private input")
        for patch in (dict(model="other"), dict(provider="other"), dict(use_memory=True),
                      dict(external_knowledge_base_ids=["outside"])):
            with self.assertRaises(ValueError):
                await trace.execute("chapter", SimpleNamespace(**{**context, **patch}))
        manager.execute.assert_not_called()
        self.assertEqual(await trace.execute("chapter", SimpleNamespace(**context)), "ok")
        self.assertEqual(len(trace.calls), 1)
        self.assertNotIn("Private input", str(trace.calls))
