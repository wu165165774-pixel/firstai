from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.r8_blueprint_evidence import (
    edition_evidence_lock,
    load_blueprint_evidence,
    load_edition_resume_evidence,
    save_edition_evidence,
    validate_current_brief_against_frozen_source,
)
from scripts.r8_edition_resume import mark_provider_recovery_pending


class R8BlueprintEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.blueprint_db_name = "blueprint_runs_20261128T063309.db"
        self.evidence_path = self.root / "blueprint.json"
        self.evidence = {
            "profile": "mystery",
            "novel_id": "b388444a-2639-4b1f-9485-e3c3cda8b23b",
            "run_id": "f9a440bc-7a46-41ca-ac2c-415109082b5a",
            "user_id": "isolated-owner",
            "blueprint_db_name": self.blueprint_db_name,
            "source_brief_sha256": "a" * 64,
            "model_configuration": {
                "provider": "deepseek", "requested_model": "deepseek-flash",
            },
            "validation": {"acceptance_allowed": True},
            "full_book_acceptance": {
                "status": "accepted", "revision": 19,
                "accepted_story_arc_count": 2,
                "accepted_chapter_plan_count": 20,
                "authoritative_persisted": True,
                "full_book_acceptance_complete": True,
            },
        }
        self.write_evidence()
        for name in (
            "novels.db", "workflow_runs.db", "temporal_graph.db",
            "memory.db", "external_knowledge.db", self.blueprint_db_name,
        ):
            (self.root / name).write_bytes(b"isolated")
        (self.root / "vector_db").mkdir()
        self.env = {
            "R8_ISOLATED_DATA_ROOT": str(self.root),
            "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE": str(self.evidence_path),
            "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256": self.digest,
            "R8_BRIEF_TO_EDITION_NOVEL_ID": self.evidence["novel_id"],
            "R8_BRIEF_TO_EDITION_USER_ID": self.evidence["user_id"],
            "R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID": self.evidence["run_id"],
            "R8_BRIEF_TO_EDITION_PROVIDER": "deepseek",
            "DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false",
            "NOVELFORGE_NOVEL_DB_PATH": str(self.root / "novels.db"),
            "NOVELFORGE_BLUEPRINT_DB_PATH": str(self.root / self.blueprint_db_name),
            "NOVELFORGE_WORKFLOW_DB_PATH": str(self.root / "workflow_runs.db"),
            "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": str(self.root / "temporal_graph.db"),
            "MEMORY_DB_PATH": str(self.root / "memory.db"),
            "EXTERNAL_KNOWLEDGE_DB_PATH": str(self.root / "external_knowledge.db"),
            "FAISS_INDEX_DIR": str(self.root / "vector_db"),
            "R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT": str(self.root / "edition.json"),
        }

    def write_evidence(self) -> None:
        raw = json.dumps(self.evidence, ensure_ascii=False).encode("utf-8")
        self.evidence_path.write_bytes(raw)
        self.digest = hashlib.sha256(raw).hexdigest()
        if hasattr(self, "env"):
            self.env["R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256"] = self.digest

    def test_explicit_complete_deepseek_source_is_accepted_read_only(self) -> None:
        result = load_blueprint_evidence(self.env)

        self.assertEqual(result["sha256"], self.digest)
        self.assertEqual(result["evidence"]["run_id"], self.env["R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID"])
        self.assertFalse(Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"]).exists())

    def test_restored_standard_database_name_is_explicitly_bound(self) -> None:
        restored = self.root / "blueprint_runs.db"
        (self.root / self.blueprint_db_name).rename(restored)
        self.evidence["blueprint_db_name"] = restored.name
        self.env["NOVELFORGE_BLUEPRINT_DB_PATH"] = str(restored)
        self.write_evidence()

        self.assertEqual(load_blueprint_evidence(self.env)["sha256"], self.digest)
        self.assertFalse(Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"]).exists())

    def test_standard_database_name_does_not_allow_other_authorities_or_paths(self) -> None:
        for name in ("novels.db", "../blueprint_runs.db", "/blueprint_runs.db",
                     "child/blueprint_runs.db", "blueprint_runs_bad.db"):
            self.evidence["blueprint_db_name"] = name
            self.write_evidence()
            with self.subTest(name=name), self.assertRaisesRegex(
                RuntimeError, "isolated database name"
            ):
                load_blueprint_evidence(self.env)

    def test_evidence_lock_can_be_reacquired_after_release(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        for _ in range(2):
            with edition_evidence_lock(output):
                self.assertFalse(output.exists())

    def test_fixed_profile_is_required_and_unrecognized_profile_fails_closed(self) -> None:
        self.evidence.pop("profile")
        self.write_evidence()
        with self.assertRaisesRegex(RuntimeError, "supported fixed Book Brief profile"):
            load_blueprint_evidence(self.env)

        for invalid in ("qwen", [], {}, 1):
            self.evidence["profile"] = invalid
            self.write_evidence()
            with self.subTest(profile=invalid), self.assertRaisesRegex(
                RuntimeError, "supported fixed Book Brief profile"
            ):
                load_blueprint_evidence(self.env)

        self.evidence["profile"] = "fantasy"
        self.write_evidence()
        self.assertEqual(load_blueprint_evidence(self.env)["evidence"]["profile"], "fantasy")

    def test_missing_or_tampered_evidence_is_rejected_without_output(self) -> None:
        for key, message in (
            ("R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE", "explicit Blueprint evidence"),
            ("R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256", "SHA-256 mismatch"),
        ):
            env = dict(self.env)
            env[key] = "" if key.endswith("EVIDENCE") else "0" * 64
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, message):
                load_blueprint_evidence(env)
        self.assertFalse(Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"]).exists())

    def test_non_deepseek_provider_model_or_policy_is_rejected(self) -> None:
        cases = (
            ("R8_BRIEF_TO_EDITION_PROVIDER", "qwen_local"),
            ("R8_BRIEF_TO_EDITION_MODEL", "qwen3:8b"),
            ("R8_BRIEF_TO_EDITION_MODEL", "deepseek-r1-distill-qwen"),
            ("DEEPSEEK_ONLY", "false"),
            ("QWEN_CHAT_ENABLED", "true"),
        )
        for key, value in cases:
            env = dict(self.env, **{key: value})
            with self.subTest(key=key, value=value), self.assertRaisesRegex(
                RuntimeError, "DeepSeek text model"
            ):
                load_blueprint_evidence(env)

    def test_partial_or_non_authoritative_blueprint_is_rejected(self) -> None:
        for field, value in (
            ("full_book_acceptance_complete", False),
            ("authoritative_persisted", False),
            ("status", "pending_story_bible"),
        ):
            self.evidence["full_book_acceptance"][field] = value
            self.write_evidence()
            with self.subTest(field=field), self.assertRaisesRegex(
                RuntimeError, "complete full-book acceptance"
            ):
                load_blueprint_evidence(self.env)
            self.evidence["full_book_acceptance"][field] = {
                "full_book_acceptance_complete": True,
                "authoritative_persisted": True,
                "status": "accepted",
            }[field]
        self.evidence["validation"]["acceptance_allowed"] = False
        self.write_evidence()
        with self.assertRaisesRegex(RuntimeError, "complete full-book acceptance"):
            load_blueprint_evidence(self.env)

    def test_binding_paths_and_run_coordinates_must_match_evidence(self) -> None:
        cases = (
            ("R8_BRIEF_TO_EDITION_NOVEL_ID", "0" * 36),
            ("R8_BRIEF_TO_EDITION_USER_ID", "another-owner"),
            ("R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID", "0" * 36),
            ("NOVELFORGE_BLUEPRINT_DB_PATH", str(self.root / "other.db")),
            ("R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT", str(self.evidence_path)),
            ("FAISS_INDEX_DIR", str(self.root / "missing-vector")),
        )
        for key, value in cases:
            env = dict(self.env, **{key: value})
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                load_blueprint_evidence(env)

    def test_existing_edition_evidence_requires_explicit_resume_mode(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        output.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "new for a fresh run"):
            load_blueprint_evidence(self.env)
        resumed = dict(self.env, R8_BRIEF_TO_EDITION_RESUME_EXISTING="true")
        self.assertEqual(load_blueprint_evidence(resumed)["sha256"], self.digest)

    def _resume_evidence(self, binding: dict) -> dict:
        digest = hashlib.sha256(
            json.dumps(
                binding,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return {
            "schema_version": 2,
            "run_binding": binding,
            "run_binding_sha256": digest,
            "idempotency_key": "r8-test-stable-key",
            "events": [],
            "chapter_runs": [],
            "accepted_chapters": [],
            "exports": {},
            "orchestration_id": None,
        }

    def test_resume_requires_exact_binding_and_nonterminal_checkpoint(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        binding = {"novel_id": self.evidence["novel_id"], "provider": "deepseek"}
        resume = self._resume_evidence(binding)
        save_edition_evidence(output, resume, create_only=True)

        loaded = load_edition_resume_evidence(output, expected_binding=binding)
        self.assertEqual(loaded["idempotency_key"], "r8-test-stable-key")
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            load_edition_resume_evidence(
                output,
                expected_binding={**binding, "provider": "qwen_local"},
            )

        mark_provider_recovery_pending(
            resume,
            {
                "status": "waiting_for_provider_recovery",
                "sequence_no": 1,
                "chapter_number": 1,
                "workflow_run_id": "workflow-402",
                "termination_reason": "provider_insufficient_balance",
                "draft_retained": True,
                "draft_characters": 2400,
                "quality_gate_passed": False,
            },
            error="DeepSeek HTTP 402: Insufficient Balance",
        )
        save_edition_evidence(output, resume, create_only=False)
        waiting = load_edition_resume_evidence(output, expected_binding=binding)
        self.assertEqual(
            waiting["checkpoint_status"],
            "waiting_for_provider_recovery",
        )
        self.assertFalse(
            waiting["pending_provider_recovery"]["quality_gate_passed"]
        )

        malformed = dict(resume)
        malformed["pending_provider_recovery"] = {
            "termination_reason": "provider_insufficient_balance",
            "quality_gate_passed": False,
        }
        save_edition_evidence(output, malformed, create_only=False)
        with self.assertRaisesRegex(RuntimeError, "provider recovery checkpoint is invalid"):
            load_edition_resume_evidence(output, expected_binding=binding)

        status_mismatch = dict(resume)
        status_mismatch["checkpoint_status"] = "running"
        save_edition_evidence(output, status_mismatch, create_only=False)
        with self.assertRaisesRegex(RuntimeError, "status is inconsistent"):
            load_edition_resume_evidence(output, expected_binding=binding)

        resume["result"] = "blocked"
        save_edition_evidence(output, resume, create_only=False)
        with self.assertRaisesRegex(RuntimeError, "Terminal"):
            load_edition_resume_evidence(output, expected_binding=binding)

    def test_resume_rejects_tampered_binding_digest_and_legacy_schema(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        binding = {"source_sha256": self.digest}
        resume = self._resume_evidence(binding)
        resume["run_binding_sha256"] = "0" * 64
        save_edition_evidence(output, resume, create_only=True)
        with self.assertRaisesRegex(RuntimeError, "digest"):
            load_edition_resume_evidence(output, expected_binding=binding)

        resume["schema_version"] = 1
        resume["run_binding_sha256"] = hashlib.sha256(b"{}").hexdigest()
        save_edition_evidence(output, resume, create_only=False)
        with self.assertRaisesRegex(RuntimeError, "schema-version-2"):
            load_edition_resume_evidence(output, expected_binding=binding)

    def test_evidence_checkpoint_is_create_only_then_atomically_replaceable(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        save_edition_evidence(output, {"checkpoint": 1}, create_only=True)
        with self.assertRaises(FileExistsError):
            save_edition_evidence(output, {"checkpoint": 2}, create_only=True)
        save_edition_evidence(output, {"checkpoint": 2}, create_only=False)
        saved = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(saved["checkpoint"], 2)
        self.assertRegex(saved["checkpoint_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(list(output.parent.glob(output.name + ".tmp.*")), [])

    def test_evidence_lock_rejects_concurrent_runner_on_same_checkpoint(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        with edition_evidence_lock(output):
            with self.assertRaisesRegex(RuntimeError, "already being advanced"):
                with edition_evidence_lock(output):
                    self.fail("a concurrent evidence writer acquired the same lock")

    def test_resume_detects_checkpoint_payload_corruption(self) -> None:
        output = Path(self.env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
        binding = {"source_sha256": self.digest}
        resume = self._resume_evidence(binding)
        save_edition_evidence(output, resume, create_only=True)
        resume["events"].append({"stage": "tampered"})
        output.write_text(json.dumps(resume), encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "checkpoint SHA-256"):
            load_edition_resume_evidence(output, expected_binding=binding)

    def test_evidence_outside_isolated_root_is_rejected(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.json"
        outside.write_bytes(self.evidence_path.read_bytes())
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        env = dict(self.env, R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE=str(outside))
        with self.assertRaisesRegex(RuntimeError, "inside the isolated root"):
            load_blueprint_evidence(env)


class BriefSnapshotBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frozen = {
            "novel_id": "same-novel", "project_revision": 2,
            "title": "Frozen title", "constraints": ["Cost cannot reset"],
            "ending_constraint": "Answer the central question", "target_word_count": 80000,
            "pov_strategy": "one limited POV per chapter", "is_ready_for_outline": True,
            "updated_at": "2026-12-11T21:10:58+00:00",
        }
        self.digest = hashlib.sha256(json.dumps(self.frozen, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def test_identical_snapshot_retains_its_full_hash(self) -> None:
        result = validate_current_brief_against_frozen_source(self.frozen, self.frozen, self.digest)
        self.assertEqual(result["current_projection_sha256"], self.digest)
        self.assertFalse(result["non_content_updated_at_differs"])

    def test_planning_touch_does_not_replace_the_frozen_snapshot_hash(self) -> None:
        current = {**self.frozen, "updated_at": "2026-12-12T20:02:40+00:00"}
        result = validate_current_brief_against_frozen_source(current, self.frozen, self.digest)
        self.assertEqual(result["frozen_snapshot_sha256"], self.digest)
        self.assertNotEqual(result["current_projection_sha256"], self.digest)
        self.assertTrue(result["non_content_updated_at_differs"])

    def test_every_non_timestamp_field_and_key_set_remains_binding(self) -> None:
        for field in self.frozen.keys() - {"updated_at"}:
            current = {**self.frozen, field: "changed", "updated_at": "later"}
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "content or source revision"):
                validate_current_brief_against_frozen_source(current, self.frozen, self.digest)
        for current in ({key: value for key, value in self.frozen.items() if key != "updated_at"},
                        {**self.frozen, "new_field": "not in the frozen source"}):
            with self.assertRaises(RuntimeError):
                validate_current_brief_against_frozen_source(current, self.frozen, self.digest)

    def test_snapshot_hash_tampering_is_not_tolerated(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            validate_current_brief_against_frozen_source(self.frozen, self.frozen, "0" * 64)
        changed = {**self.frozen, "updated_at": "different frozen snapshot"}
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            validate_current_brief_against_frozen_source(changed, changed, self.digest)


if __name__ == "__main__":
    unittest.main()
