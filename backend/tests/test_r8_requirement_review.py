import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.audit_blueprint_plan_deepseek import _canonical, _sha256, _system_prompt_for_profile
from scripts.r8_requirement_review import verify_requirement_review


class RequirementReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "evidence").mkdir()
        self.db = self.root / "plans.db"
        self.db.touch()
        self.payload = {"coverage_report": {
            "unresolved_count": 1, "conflict_count": 0,
            "requirements": [{"requirement_id": "REQ-002", "status": "unresolved"}],
        }}
        self.path = "chapters.9.candidate.scene_beats[0].summary"
        self.paths = {self.path: "林父坚持去花坛分苗。"}
        self.note = {"reason": "他选择保留自己的日程。", "evidence": [
            {"path": self.path, "excerpt": "林父坚持去花坛分苗"},
        ]}
        self.review = {"overall_status": "pass", "findings": [], "unresolved_requirements": []}
        self.decision = {
            "reviewer": "test-supervisor", "run_id": "run", "revision": 12,
            "decision": "confirm_unresolved_planning_requirements",
            "audit_path": "plan-audit.json", "requirements": {"REQ-002": self.note}, "findings": {},
        }
        self.args = dict(root=self.root, database=self.db, run_id="run", profile="realism",
                         revision=12, model="deepseek-test", unresolved_ids={"REQ-002"})
        loader = patch("scripts.r8_requirement_review._load_candidate", return_value=(self.payload, self.paths))
        self.addCleanup(loader.stop)
        loader.start()

    def freeze(self, **changes):
        raw = json.dumps(self.review, ensure_ascii=False)
        audit = {
            "run_id": "run", "database_name": self.db.name, "fixture_profile": "realism",
            "input_sha256": _sha256(_canonical(self.payload)), "input_payload": self.payload,
            "system_prompt": _system_prompt_for_profile("realism"), "validation_errors": [],
            "model_calls": [dict(provider="deepseek", model="deepseek-test", request_model="deepseek-test",
                                 raw_content=raw, raw_content_sha256=_sha256(raw))],
            "review": self.review, "review_status": "advisory_pass", **changes,
        }
        encoded = json.dumps(audit).encode()
        (self.root / "plan-audit.json").write_bytes(encoded)
        self.decision["audit_sha256"] = hashlib.sha256(encoded).hexdigest()
        raw = json.dumps(self.decision).encode()
        digest = hashlib.sha256(raw).hexdigest()
        self.args["decision_sha256"] = digest
        (self.root / "evidence" / f"requirements_{digest}.json").write_bytes(raw)

    def test_exact_review_is_not_independent_acceptance(self):
        self.freeze()
        result = verify_requirement_review(**self.args)
        self.assertFalse(result["independent_human_review"])
        self.assertEqual(result["requirement_ids"], ["REQ-002"])
        self.assertFalse(self.db.read_bytes())

    def test_missing_stale_and_edited_decisions_are_rejected(self):
        self.freeze()
        for change in ({"decision_sha256": ""}, {"revision": 14}, {"model": "deepseek-other"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify_requirement_review(**{**self.args, **change})
        (self.root / "plan-audit.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "digest"):
            verify_requirement_review(**self.args)
        self.freeze()
        self.payload["changed"] = True
        with self.assertRaisesRegex(ValueError, "current candidate"):
            verify_requirement_review(**self.args)

    def test_cannot_confirm_requirements_with_a_brief_or_invented_quote(self):
        for path, excerpt in (("book_brief.constraints[0]", "林父"), (self.path, "他已去医院")):
            self.note["evidence"] = [dict(path=path, excerpt=excerpt)]
            self.freeze()
            with self.assertRaisesRegex(ValueError, "citation"):
                verify_requirement_review(**self.args)
        self.decision["requirements"] = {}
        self.freeze()
        with self.assertRaisesRegex(ValueError, "assessment"):
            verify_requirement_review(**self.args)

    def test_cannot_relabel_review_or_ignore_findings(self):
        self.review.update(overall_status="review_required", findings=[
            {"severity": "minor", "evidence": self.note["evidence"]},
        ])
        self.freeze()
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            verify_requirement_review(**self.args)
        self.freeze(review_status="advisory_review_required")
        with self.assertRaisesRegex(ValueError, "assessment"):
            verify_requirement_review(**self.args)
        self.decision["findings"]["0"] = self.note
        self.review["findings"][0]["severity"] = "blocking"
        self.freeze(review_status="advisory_review_required")
        with self.assertRaisesRegex(ValueError, "blocking"):
            verify_requirement_review(**self.args)
