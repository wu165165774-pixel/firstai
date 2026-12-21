from __future__ import annotations

import copy
import json
import re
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

    def test_providerless_cross_chapter_cleanup_is_replayed_and_strictly_bound(self):
        from app.chapter_length import character_count

        prefix = "本章开头。\n\n"
        repeated = "甲" * 50
        source = prefix + repeated + "\n\n本章结尾。"
        normalized = re.sub(r"\s+", "", source)
        start = len(re.sub(r"\s+", "", prefix))
        positions = [index for index, char in enumerate(source) if not char.isspace()]
        raw_start = positions[start]
        raw_end = positions[start + len(repeated) - 1] + 1
        before = source[:raw_start].rstrip()
        after = source[raw_end:].lstrip()
        cleaned = before + "\n\n" + after
        cleanup = dict(
            stage="rewrite", agent="deterministic_cross_chapter_cleanup", round_index=2,
            attempt_index=1, provider="", model="", success=True, finish_reason=None,
            content=cleaned,
            metadata=dict(
                rewrite_mode="deterministic_cross_chapter_cleanup", source_rewrite_mode="full_revision",
                removed_cross_chapter_occurrences=1,
                removed_cross_chapter_non_whitespace_characters=character_count(source) - character_count(cleaned),
                cross_chapter_repetition=dict(
                    chapter_number=17, character_count=50, content_start=start, excerpt=repeated,
                ),
            ),
        )
        draft = dict(stage="draft", agent="chapter", provider="deepseek", model="deepseek-flash",
                     success=True, content="初稿")
        rewrite = dict(stage="rewrite", agent="rewrite", round_index=2, attempt_index=1,
                       provider="deepseek", model="deepseek-flash", success=True,
                       finish_reason="stop", content=source,
                       metadata=dict(llm_called=True, rewrite_mode="full_revision"))
        review = dict(stage="review", agent="review", provider="deepseek", model="deepseek-flash",
                      success=True, content="审核")
        baseline = dict(result=dict(metadata=dict(chapter_number=18), workflow_steps=[draft, rewrite, cleanup, review]))

        frozen_chapters = {17: "第十七章。" + repeated}
        check = lambda run: verify_steps(run, "deepseek-flash", frozen_chapters=frozen_chapters)
        self.assertEqual(check(baseline), "draft")
        mutations = (
            lambda run: run["result"]["workflow_steps"][2].update(agent="rewrite"),
            lambda run: run["result"]["workflow_steps"][2].update(provider="other"),
            lambda run: run["result"]["workflow_steps"][2]["metadata"].update(removed_cross_chapter_occurrences=2),
            lambda run: run["result"]["workflow_steps"][2]["metadata"].update(
                removed_cross_chapter_non_whitespace_characters=49),
            lambda run: run["result"]["workflow_steps"][2]["metadata"]["cross_chapter_repetition"].update(
                excerpt="changed"),
            lambda run: run["result"]["workflow_steps"][2].update(content="unreplayed text"),
            lambda run: run["result"]["workflow_steps"][1].update(content="different rewrite"),
        )
        for index, mutate in enumerate(mutations):
            changed = copy.deepcopy(baseline)
            mutate(changed)
            with self.subTest(index=index), self.assertRaises(RuntimeError):
                check(changed)
        frozen_chapters[17] = "unrelated frozen prose"
        with self.assertRaisesRegex(RuntimeError, "frozen prior chapter"):
            check(baseline)
