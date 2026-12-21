from __future__ import annotations

import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import test_blueprint_runs as fixtures
from app.blueprints.critic_advisory import BlueprintCoverageCriticService
from app.blueprints.schemas import (
    BlueprintArcBatchGenerateRequest, BlueprintChapterBatchGenerateRequest, BlueprintFullBookCompilationRequest,
)
from app.config.settings import settings
from app.llm.schemas import ChatResponse
from scripts.run_blueprint_creative_proposal import frozen_source, run_proposal
from scripts.run_blueprint_critic_advisory import ReviewOptions, file_sha256


class BlueprintCreativeProposalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.BlueprintRunServiceTests("test_critic_api_preserves_workspace_and_domain_on_success_and_failure")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        service = self.fixture.service
        run = await self.fixture.ready_run()
        run = service.save_full_book_compilation(self.fixture.novel_id, run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=run.revision))
        batch = await service.generate_arc_candidate_batch(self.fixture.novel_id, run.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=run.revision, max_items=10))
        run = batch.run
        for _ in range(2):
            batch = await service.generate_chapter_candidate_batch(self.fixture.novel_id, run.run_id,
                BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=run.revision, max_items=20))
            run = batch.run
        novel = Path(self.fixture.novel_storage.db_path)
        blueprint = Path(self.fixture.workspace_path)
        self.root = novel.parent
        self.options = ReviewOptions(
            novel_db=novel, blueprint_db=blueprint, evidence_dir=self.root / "proposal-evidence",
            novel_id=self.fixture.novel_id, run_id=run.run_id, user_id="blueprint-user",
            expected_novel_sha256=file_sha256(novel), expected_blueprint_sha256=file_sha256(blueprint),
            expected_run_revision=run.revision, expected_candidate_revision=run.candidate_revision,
            expected_compilation_revision=1,
        )
        _, _, _, self.document = frozen_source(self.options)
        catalog = BlueprintCoverageCriticService._source_catalog(self.document, "S")
        ids = {path: source_id for source_id, path in catalog.items()}
        bible = self.document["story_bible"]
        self.payload = {
            "status": "optional_creative_proposal", "title": "合成提案协议测试", "problem": "仅测试数据边界，不是文学质量。",
            "existing_basis": [
                {"source_id": ids["book_brief.premise"], "excerpt": self.document["book_brief"]["premise"]},
                {"source_id": ids["story_bible.rules[0].constraint"], "excerpt": bible["rules"][0]["constraint"]},
            ],
            "proposed_method": "合成方案，不应用。", "necessary_story_bible_additions": ["合成新设定，待裁定。"],
            "chapter_steps": [
                {"chapter_number": number, "kind": kind, "participants": [bible["characters"][0]["canonical_name"]],
                 "location": bible["locations"][0]["name"], "precondition": "合成前提", "action": "合成动作",
                 "observable_result": "拟议结果", "irreversible_cost_or_risk": "合成风险"}
                for number, kind in ((12, "preparation"), (13, "verification"), (14, "first_trial"))
            ],
            "downstream_impacts": ["后续依赖需要重建"], "limits_and_risks": ["语义尚未审查"],
            "unresolved_decisions": ["不得推定已批准"],
        }
        self.manager = Mock(chat=AsyncMock(return_value=ChatResponse(
            content=json.dumps(self.payload, ensure_ascii=False), model="deepseek-test", provider="deepseek", finish_reason="stop",
        )))

    def read(self, name, options=None):
        return json.loads(((options or self.options).evidence_dir / name).read_text(encoding="utf-8"))

    def response_payload(self):
        self.manager.chat.return_value.content = json.dumps(self.payload, ensure_ascii=False)

    async def test_new_proposal_is_cited_but_not_applied_accepted_or_semantically_verified(self):
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "proposal_generated")
        self.assertEqual(result["source_database_hashes_before"], result["source_database_hashes_after"])
        for flag in ("persisted", "applied", "accepted", "production_written", "semantic_correctness_verified"):
            self.assertFalse(result[flag])
        self.assertEqual(self.read("proposal.json")["proposal"]["necessary_story_bible_additions"], ["合成新设定，待裁定。"])
        self.assertTrue(self.read("proposal.json")["requires_supervisor_adjudication"])
        request = self.manager.chat.await_args.args[1]
        self.assertEqual(request.provider, "deepseek")
        self.assertEqual(request.model, settings.deepseek_model)
        self.assertEqual(request.response_format, "json_object")
        self.assertIn("不能伪称", json.loads(request.messages[1].content)["task"])
        self.manager.chat.assert_awaited_once()

    async def test_real_provider_lane_disables_sdk_retries_and_bounds_timeout(self):
        provider = Mock(chat=AsyncMock(return_value=self.manager.chat.return_value))
        original_client = provider.client
        with patch("app.llm.providers.deepseek.DeepSeekProvider", return_value=provider):
            result = await run_proposal(self.options)
        self.assertEqual(result["result"], "proposal_generated")
        original_client.with_options.assert_called_once_with(max_retries=0, timeout=180)
        provider.chat.assert_awaited_once()
        self.assertEqual(self.read("preflight.json")["provider_max_retries"], 0)

    async def test_revision_request_carries_transfer_chronology_and_rule_disclosure_feedback(self):
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "proposal_generated")
        request = self.manager.chat.await_args.args[1]
        task = json.loads(request.messages[1].content)["task"]
        for requirement in (
            "记忆如何从献出者进入封印", "供给记忆与施术损耗", "逐项披露",
            "第11章closing_state", "先安排苏禾申请登记、祁夜主动签署、登记生效",
        ):
            self.assertIn(requirement, task)
        self.assertEqual(request.metadata["prompt_revision"], "self_donation_method_v2")
        self.assertFalse(result["semantic_correctness_verified"])

    async def test_bad_hash_revision_owner_or_scope_never_calls_model(self):
        for i, change in enumerate((
            {"expected_novel_sha256": "0" * 64}, {"expected_run_revision": 9999},
            {"user_id": "wrong-owner"}, {"scope": "foundation"},
        )):
            options = replace(self.options, evidence_dir=self.root / f"reject-{i}", **change)
            result = await run_proposal(options, manager=self.manager)
            self.assertEqual(result["result"], "failed")
            self.assertEqual(result["model_calls"], 0)
        self.manager.chat.assert_not_awaited()

    async def test_malformed_duplicate_nonfinite_and_fenced_json_are_not_repaired(self):
        for i, content in enumerate(("{", '{"status":"a","status":"b"}', '{"value":NaN}', '```json\n{}\n```')):
            options = replace(self.options, evidence_dir=self.root / f"bad-json-{i}")
            self.manager.chat.return_value.content = content
            result = await run_proposal(options, manager=self.manager)
            self.assertEqual(result["result"], "failed")
            self.assertEqual(result["model_calls"], 1)
            self.assertEqual(self.read("raw_response.json", options)["content"], content)
            self.assertFalse((options.evidence_dir / "proposal.json").exists())
        self.assertEqual(self.manager.chat.await_count, 4)

    async def test_wrong_source_id_and_nonverbatim_quote_are_rejected(self):
        self.payload["existing_basis"][0]["source_id"] = "S99999"
        self.response_payload()
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertIn("nonverbatim", result["validation_reason"])

    async def test_unlisted_participant_or_location_is_rejected(self):
        for i, field in enumerate(("participants", "location")):
            step = self.payload["chapter_steps"][0]
            original = step[field]
            step[field] = ["新人物"] if field == "participants" else "新神殿"
            self.response_payload()
            result = await run_proposal(replace(self.options, evidence_dir=self.root / f"entity-{i}"), manager=self.manager)
            self.assertEqual(result["result"], "failed")
            step[field] = original

    async def test_trial_must_follow_preparation_and_verification_at_requested_coordinates(self):
        self.payload["chapter_steps"][1]["kind"] = "first_trial"
        self.response_payload()
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertIn("sequence", result["validation_reason"])

    async def test_response_cannot_claim_automatic_acceptance(self):
        self.payload["accepted"] = True
        self.response_payload()
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertFalse(result["accepted"])

    async def test_truncation_and_wrong_provider_are_fail_closed(self):
        for i, change in enumerate(({"finish_reason": "length"}, {"provider": "qwen_local"}, {"model": "qwen3:8b"})):
            response = self.manager.chat.return_value.model_copy(update=change)
            manager = Mock(chat=AsyncMock(return_value=response))
            options = replace(self.options, evidence_dir=self.root / f"response-{i}")
            result = await run_proposal(options, manager=manager)
            self.assertEqual(result["result"], "failed")
            self.assertTrue(result["response_received"])
            manager.chat.assert_awaited_once()

    async def test_legacy_qwen_source_is_rejected_before_any_creative_iteration(self):
        with sqlite_connection(self.options.blueprint_db) as conn:
            request = json.loads(conn.execute("SELECT request_json FROM blueprint_runs WHERE run_id=?",
                (self.options.run_id,)).fetchone()[0])
            request.update(provider="qwen_local", model="qwen3:8b")
            conn.execute("UPDATE blueprint_runs SET request_json=? WHERE run_id=?",
                (json.dumps(request), self.options.run_id))
        options = replace(self.options, expected_blueprint_sha256=file_sha256(self.options.blueprint_db))
        result = await run_proposal(options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertIn("DeepSeek-origin", result["validation_reason"])
        self.assertEqual(result["model_calls"], 0)
        self.manager.chat.assert_not_awaited()

    async def test_sqlite_sidecar_is_preserved_and_blocks_call(self):
        sidecar = Path(str(self.options.blueprint_db) + "-journal")
        sidecar.write_bytes(b"keep")
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(sidecar.read_bytes(), b"keep")
        self.manager.chat.assert_not_awaited()

    async def test_source_byte_change_prevents_valid_proposal(self):
        response = self.manager.chat.return_value

        async def change(*_args):
            with sqlite_connection(self.options.novel_db) as conn:
                conn.execute("CREATE TABLE unrelated_external_write (value TEXT)")
            return response

        self.manager.chat.side_effect = change
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertIn("bytes changed", result["validation_reason"])
        self.assertTrue((self.options.evidence_dir / "raw_response.json").exists())

    async def test_external_exception_is_redacted_without_retry(self):
        secret = "sk-do-not-save-test-key"
        self.manager.chat.side_effect = RuntimeError("provider error " + secret)
        result = await run_proposal(self.options, manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertIsNone(result["validation_reason"])
        for path in self.options.evidence_dir.iterdir():
            self.assertNotIn(secret, path.read_text(encoding="utf-8"))
        self.manager.chat.assert_awaited_once()

    async def test_existing_evidence_cannot_be_overwritten(self):
        await run_proposal(self.options, manager=self.manager)
        before = {p.name: file_sha256(p) for p in self.options.evidence_dir.iterdir()}
        with self.assertRaises(FileExistsError):
            await run_proposal(self.options, manager=self.manager)
        self.assertEqual(before, {p.name: file_sha256(p) for p in self.options.evidence_dir.iterdir()})
        self.manager.chat.assert_awaited_once()
