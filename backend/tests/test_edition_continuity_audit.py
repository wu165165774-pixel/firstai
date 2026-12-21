import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.llm.schemas import ChatResponse
from scripts.audit_edition_continuity_deepseek import (
    PROMPT, assess, audit, indexed_text, replay_audit, verify_quotes,
)


class EditionContinuityAuditTests(unittest.TestCase):
    def setUp(self):
        self.chapters = ["他在上周带走了收据。", "她今天还没见过收据。"]
        self.coverage = [{"chapter": i, "quote": text} for i, text in enumerate(self.chapters, 1)]
        self.finding = {"kind": "missing_link", "explanation": "两人之间没有交接记录。",
                        "evidence": self.coverage}
        self.raw = json.dumps({"coverage": self.coverage, "findings": [self.finding]}, ensure_ascii=False)
        self.model = "deepseek-test"
        _, self.index = indexed_text(self.chapters)
        refs = list(self.index)
        self.response = ChatResponse(provider="deepseek", model=self.model, finish_reason="stop",
                                     content=json.dumps({"coverage": refs,
                                                         "findings": [{**self.finding, "evidence": refs}]}))

    def test_findings_are_only_advisory_and_bound_to_raw_text(self):
        record = assess(self.response, self.chapters, self.model, self.index)
        self.assertEqual(record["status"], "findings_for_review")
        self.assertEqual(record["raw_content"], self.response.content)
        self.assertEqual(record["review"]["findings"], [self.finding])
        for update in ({"model": "different"}, {"provider": "different"}, {"finish_reason": "length"},
                       {"content": self.raw[:-1]}, {"content": self.raw + self.raw}, {"content": self.raw},
                       {"content": self.response.content.replace("2.1", "2.99")}):
            result = assess(self.response.model_copy(update=update), self.chapters, self.model, self.index)
            self.assertEqual(result["status"], "unverified")
            self.assertNotIn("review", result)

    def test_rejects_missing_coverage_ambiguous_or_wrong_chapter_quotes(self):
        first, last = self.coverage
        for coverage, proof in (([first], self.coverage), ([last, first], self.coverage),
                                (self.coverage, [first, first]), (self.coverage, [first]),
                                (self.coverage, [first, {**last, "chapter": 3}]),
                                (self.coverage, [first, {**last, "quote": first["quote"]}])):
            raw = json.dumps({"coverage": coverage, "findings": [{**self.finding, "evidence": proof}]})
            with self.assertRaises(ValueError):
                verify_quotes(raw, self.chapters)
        with self.assertRaises(ValueError):
            verify_quotes(self.raw, [self.chapters[0] * 2, self.chapters[1]])

    def test_offline_replay_reconstructs_each_claim_and_rejects_changed_inputs(self):
        checked = {
            "result": "ok", "scope": "book_only", "human_review": "not_evaluated",
            "release_decision": "pending", "chapter_count": 2, "word_count": 20,
            "edition_id": "ed", "edition_snapshot_sha256": "e" * 64,
            "reader_packet_sha256": "b" * 64, "book_run": {"path": "run.json", "sha256": "a" * 64},
        }
        text, _ = indexed_text(self.chapters)
        record = {
            "schema_version": 2, "scope": "model_advisory_only", "book": checked,
            "system_prompt": PROMPT, "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "requested_model": self.model, "reasoning_effort": "none", "max_tokens": 12000,
            "human_review": False, "authoritative_persisted": False,
            **assess(self.response, self.chapters, self.model, self.index),
        }
        summary = replay_audit(record, checked, self.chapters)
        self.assertEqual(summary["chapters_verified"], 2)
        self.assertEqual(summary["findings"], 1)
        self.assertEqual(summary["evidence_quotes"], 2)
        self.assertNotIn("decision", summary)
        self.assertNotIn(self.chapters[0], json.dumps(summary, ensure_ascii=False))
        self.assertNotIn("raw_content", summary)
        changed = self.response.content.replace("2.1", "2.99")
        for update in (
            {"scope": "accepted"}, {"provider": "other"}, {"finish_reason": "length"},
            {"human_review": True}, {"authoritative_persisted": True}, {"error": "invalid"},
            {"book": {**checked, "edition_id": "other"}}, {"book": {**checked, "book_run": {}}},
            {"book": {**checked, "reader_packet_sha256": "7" * 64}},
            {"requested_model": "different"}, {"model": "deepseek-other"}, {"system_prompt": "custom"},
            {"input_sha256": "0" * 64}, {"raw_content_sha256": "0" * 64},
            {"status": "no_findings_reported"}, {"review": {"coverage": self.coverage, "findings": []}},
            {"raw_content": changed, "raw_content_sha256": hashlib.sha256(changed.encode()).hexdigest()},
        ):
            with self.subTest(fields=list(update)), self.assertRaises(ValueError):
                replay_audit({**record, **update}, checked, self.chapters)
        with self.assertRaises(ValueError):
            replay_audit(record, checked, self.chapters[::-1])

    def test_two_distinct_spans_in_one_chapter_do_not_replace_another_chapter(self):
        first, last = self.coverage
        second = {"chapter": 1, "quote": "她把旧登记表拿了回去。"}
        chapters = [self.chapters[0] + second["quote"], self.chapters[1]]
        def reply(items):
            return json.dumps({"coverage": self.coverage, "findings": [{**self.finding, "evidence": items}]})
        self.assertEqual(len(verify_quotes(reply([first, second, last]), chapters).findings), 1)
        for proof in ([first, second], [first, last, second], [first, first, last]):
            with self.assertRaises(ValueError):
                verify_quotes(reply(proof), chapters)

    def test_single_call_no_planning_or_scores_and_preserved_failed_response(self):
        settings = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                   deepseek_model=self.model, deepseek_api_key="test")
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp).resolve()
            root = parent / "r8_test"
            root.mkdir()
            check = {"marker": "do-not-forward"}
            # Load the provider registry with real settings before substituting
            # the audit's minimal settings, even when this test runs by itself.
            with (patch("app.llm.bootstrap.llm_manager.chat", new_callable=AsyncMock) as chat,
                  patch("app.config.settings.get_settings", return_value=settings),
                  patch("scripts.audit_edition_continuity_deepseek.verified_text",
                        return_value=(check, self.chapters))):
                chat.return_value = self.response.model_copy(update={"content": "invalid"})
                with self.assertRaisesRegex(RuntimeError, "Unverified"):
                    asyncio.run(audit(parent, parent, root, "run.json"))
                chat.assert_awaited_once()
                provider, req = chat.await_args.args
                self.assertEqual((provider, req.model), ("deepseek", self.model))
                self.assertEqual(req.reasoning_effort, "none")
                self.assertEqual(req.messages[1].content, "第1章\n[1.1]他在上周带走了收据。\n第2章\n[2.1]她今天还没见过收据。")
                file, = (root / "continuity_audit").glob("*.json")
                saved = json.loads(file.read_bytes())
                self.assertEqual(saved["raw_content"], "invalid")
                self.assertEqual(saved["status"], "unverified")
                self.assertFalse(saved["human_review"] or saved["authoritative_persisted"])
                settings.deepseek_only = False
                with self.assertRaisesRegex(RuntimeError, "DeepSeek-only"):
                    asyncio.run(audit(parent, parent, root, "run.json"))
                chat.assert_awaited_once()

    def test_index_never_discards_text_or_assigns_a_reference_to_repeated_prose(self):
        repeated = "这行重复了不可以引用。"
        source = repeated + "\n" + "春" * 65 + "，" + "天" * 52 + "。\n" + repeated
        text, index = indexed_text([source])
        self.assertEqual("".join(line.split("]", 1)[1] for line in text.splitlines()[1:]),
                         source.replace("\n", ""))
        self.assertEqual(len(index), 2)
        self.assertNotIn(repeated, {q.quote for q in index.values()})
