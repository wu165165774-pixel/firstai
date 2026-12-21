from __future__ import annotations

import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import test_blueprint_runs as fixtures
from app.agents.schemas import AgentResult
from app.blueprints.schemas import (
    BlueprintArcBatchGenerateRequest,
    BlueprintChapterBatchGenerateRequest,
    BlueprintFullBookCompilationRequest,
)
from app.novels.storage import NovelProjectStorage
from scripts.run_blueprint_critic_advisory import (
    ReadOnlyNovelStorage,
    ReviewOptions,
    file_sha256,
    run_review,
)


class BlueprintCriticRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        environment = patch.dict("os.environ", {"NOVELFORGE_TEST_IN_MEMORY": "0"})
        environment.start()
        self.addCleanup(environment.stop)
        self.fixture = fixtures.BlueprintRunServiceTests(
            "test_critic_api_preserves_workspace_and_domain_on_success_and_failure",
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.run = await self.fixture.ready_run()
        self.root = Path(self.fixture.novel_storage.db_path).parent
        self.manager = Mock(execute=AsyncMock(return_value=AgentResult(
            agent="review", provider="deepseek", model="deepseek-flash", finish_reason="stop",
            content=json.dumps({"decision": "pass", "summary": "未发现额外问题。", "findings": []}),
        )))

    def options(self, **overrides):
        novel_db = Path(self.fixture.novel_storage.db_path)
        blueprint_db = Path(self.fixture.workspace_path)
        values = dict(
            novel_db=novel_db,
            blueprint_db=blueprint_db,
            evidence_dir=self.root / "evidence",
            novel_id=self.fixture.novel_id,
            run_id=self.run.run_id,
            user_id="blueprint-user",
            expected_novel_sha256=file_sha256(novel_db),
            expected_blueprint_sha256=file_sha256(blueprint_db),
            expected_run_revision=self.run.revision,
            expected_candidate_revision=self.run.candidate_revision,
            scope="foundation",
        )
        values.update(overrides)
        return ReviewOptions(**values)

    def evidence(self, name):
        return json.loads((self.root / "evidence" / name).read_text(encoding="utf-8"))

    async def test_foundation_run_records_exact_request_response_report_and_hashes(self):
        options = self.options()
        result = await run_review(options, agent_manager=self.manager)

        self.assertEqual(result["result"], "completed")
        self.assertEqual(result["decision"], "no_additional_finding")
        self.assertEqual(result["scope"], "foundation")
        self.assertEqual(result["model_call_attempts"], 1)
        self.assertEqual(result["source_database_hashes_before"], result["source_database_hashes_after"])
        self.assertFalse(result["persisted"])
        self.assertFalse(result["acceptance_performed"])
        self.assertFalse(result["semantic_correctness_verified"])
        self.assertEqual(self.evidence("raw_response.json")["content"], self.manager.execute.return_value.content)
        self.assertEqual(self.evidence("input.json")["context"]["provider"], "deepseek")
        self.assertTrue(self.evidence("preflight.json")["sqlite_query_only"])
        self.assertEqual(self.evidence("report.json")["review_scope"], "foundation")
        self.manager.execute.assert_awaited_once()

    async def test_source_id_findings_are_resolved_and_do_not_trigger_acceptance(self):
        async def review(_agent, context):
            source = json.loads(context.instruction)["brief"]["premise"]
            return AgentResult(
                agent="review", provider="deepseek", model="deepseek-flash", finish_reason="stop",
                content=json.dumps({
                    "decision": "review_required", "summary": "合成来源引用测试。",
                    "findings": [{
                        "category": "coverage", "severity": "minor",
                        "issue": "仅验证引用归位。", "recommendation": "不改动故事。",
                        "brief_source_id": source["source_id"], "brief_excerpt": source["text"],
                    }],
                }),
            )
        self.manager.execute.side_effect = review
        result = await run_review(self.options(), agent_manager=self.manager)
        self.assertEqual(result["result"], "completed")
        self.assertEqual(result["decision"], "review_required")
        self.assertEqual(self.evidence("report.json")["findings"][0]["brief_path"], "premise")
        self.assertFalse(result["acceptance_performed"])

    async def test_full_book_run_reads_all_plans_from_readonly_storage(self):
        service = self.fixture.service
        saved = service.save_full_book_compilation(
            self.fixture.novel_id, self.run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=self.run.revision),
        )
        arcs = await service.generate_arc_candidate_batch(
            self.fixture.novel_id, self.run.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=10),
        )
        current = arcs.run
        for _ in range(2):
            batch = await service.generate_chapter_candidate_batch(
                self.fixture.novel_id, self.run.run_id,
                BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=current.revision, max_items=20),
            )
            current = batch.run
        self.run = current
        result = await run_review(self.options(scope="full_book", expected_compilation_revision=1), agent_manager=self.manager)
        self.assertEqual(result["result"], "completed")
        self.assertEqual(result["reviewed_chapter_count"], 40)
        self.assertEqual(result["reviewed_arc_count"], 5)
        self.assertEqual(len(json.loads(self.manager.execute.await_args.args[1].instruction)["candidate"]["planning"]["chapters"]), 40)
        self.assertEqual(result["source_database_hashes_before"], result["source_database_hashes_after"])

    async def test_missing_full_book_compilation_is_rejected_before_call(self):
        result = await run_review(self.options(scope="full_book", expected_compilation_revision=1), agent_manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["model_call_attempts"], 0)
        self.manager.execute.assert_not_awaited()

    async def test_wrong_hash_revision_and_owner_are_rejected_before_call(self):
        baseline = self.options()
        for index, changes in enumerate((
            {"expected_novel_sha256": "0" * 64},
            {"expected_candidate_revision": self.run.candidate_revision + 1},
            {"user_id": "wrong-owner"},
            {"scope": "full_book"},
        )):
            with self.subTest(changes=changes):
                options = replace(baseline, evidence_dir=self.root / f"failure-{index}", **changes)
                result = await run_review(options, agent_manager=self.manager)
                self.assertEqual(result["result"], "failed")
                self.assertEqual(result["model_call_attempts"], 0)
        self.manager.execute.assert_not_awaited()

    async def test_existing_evidence_directory_is_never_reused(self):
        options = self.options()
        await run_review(options, agent_manager=self.manager)
        before = {path.name: file_sha256(path) for path in options.evidence_dir.iterdir()}
        with self.assertRaises(FileExistsError):
            await run_review(options, agent_manager=self.manager)
        self.assertEqual({path.name: file_sha256(path) for path in options.evidence_dir.iterdir()}, before)
        self.manager.execute.assert_awaited_once()

    async def test_invalid_response_preserves_raw_evidence_without_retry(self):
        self.manager.execute.return_value.content = '{"decision":'
        result = await run_review(self.options(), agent_manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["model_call_attempts"], 1)
        self.assertTrue(result["response_received"])
        self.assertTrue(result["source_databases_unchanged"])
        self.assertEqual(self.evidence("raw_response.json")["content"], '{"decision":')
        self.assertFalse((self.root / "evidence" / "report.json").exists())
        self.manager.execute.assert_awaited_once()

    async def test_provider_error_is_redacted_and_never_retried(self):
        secret = "sk-runner-test-secret-do-not-record"
        self.manager.execute.side_effect = RuntimeError("provider error " + secret)
        result = await run_review(self.options(), agent_manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["model_call_attempts"], 1)
        self.assertFalse(result["response_received"])
        for path in (self.root / "evidence").iterdir():
            self.assertNotIn(secret, path.read_text(encoding="utf-8"))
        self.manager.execute.assert_awaited_once()

    async def test_sqlite_sidecar_is_preserved_and_prevents_model_call(self):
        options = self.options()
        sidecar = Path(str(options.blueprint_db) + "-journal")
        sidecar.write_bytes(b"retained test evidence")
        result = await run_review(options, agent_manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["model_call_attempts"], 0)
        self.assertEqual(sidecar.read_bytes(), b"retained test evidence")
        self.manager.execute.assert_not_awaited()

    async def test_changed_database_bytes_are_rejected_even_without_revision_change(self):
        options = self.options()
        response = self.manager.execute.return_value

        async def change_source(*_args):
            with sqlite_connection(options.novel_db) as connection:
                connection.execute("CREATE TABLE external_change (id INTEGER)")
            return response

        self.manager.execute.side_effect = change_source
        result = await run_review(options, agent_manager=self.manager)
        self.assertEqual(result["result"], "failed")
        self.assertFalse(result["source_databases_unchanged"])
        self.assertIn("bytes changed", result["validation_reason"])
        self.assertTrue((options.evidence_dir / "raw_response.json").exists())
        self.assertFalse((options.evidence_dir / "report.json").exists())
        self.manager.execute.assert_awaited_once()

    def test_readonly_storage_never_initializes_schema_and_sqlite_rejects_writes(self):
        path = Path(self.fixture.novel_storage.db_path)
        before = file_sha256(path)
        with patch.object(NovelProjectStorage, "_init_db", side_effect=AssertionError("must not initialize")):
            storage = ReadOnlyNovelStorage(path)
            with storage._connect() as connection:
                self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("CREATE TABLE forbidden_write (id INTEGER)")
        self.assertEqual(file_sha256(path), before)
