from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from app.workflows.book_passages import BookPassages, PASSAGES
from test_chapter_workflow import make_result, review_json
import test_chapter_workflow as chapter_tests


class BookEditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.source = "次晨她推开门。\r\n\r\n登记的是听证室，四点到六点。\r\n  \n窗外最后一班车从雨里开了过来。她合上笔记本，听见走廊里传来脚步声。\n"
        self.prior = ((1, "她走到车站。"),)
        self.reply = '{"2":"登记的是听证室，晚上七点到八点。"}'
        digest = hashlib.sha256(self.source.encode()).hexdigest()
        self.request = chapter_tests.ChapterWorkflowTests()._request(
            auto_rewrite=False, max_revision_rounds=0,
            metadata={"generation_target": "book_revision", "book_revision_task_id": "t",
                      "book_revision_branch_id": "b", "source_content_hash": digest,
                      "book_revision_finding_ids": ["f"], PASSAGES: {
                          "task_id": "t", "sha256": digest,
                          "spans": [{"start": 2, "end": 2, "aim": 18, "objective": "恢复已登记时段",
                                     "excluded": ["四点到六点"]}]}},
        )

    def bind(self):
        return BookPassages.bind(self.request, self.source, 50, self.prior)

    def workflow(self, replies):
        manager = SimpleNamespace(execute=AsyncMock(side_effect=replies))
        factory = chapter_tests.ChapterWorkflowTests._grounded_workflow
        wf = factory(manager, target_word_count=50, accepted=self.prior)
        g = wf._grounding_service.resolve(self.request)
        wf._grounding_service.resolve = lambda _: replace(
            g, book_revision_source_content=self.source,
            metadata={**g.metadata, "book_revision_source_validated": True},
            schedule_context='ADJACENT_SCHEDULES\n[]',
        )
        return manager, wf

    def test_rejects_ambiguous_scope_and_changes_to_the_baseline(self):
        spec = self.request.metadata[PASSAGES]
        original = spec["spans"][0]
        for spans in ([original, original], [{**original, "end": 4}],
                      [{**original, "start": True}], [{**original, "end": 3}],
                      [{**original, "aim": 2000}]):
            spec["spans"] = spans
            with self.assertRaises(ValueError):
                self.bind()
        spec["spans"] = [original]
        self.bind()
        for change in ({"auto_rewrite": True}, {"minimum_overall_score": 79},
                       {"provider": "other"}, {"require_all_issues_resolved": False}):
            with self.assertRaises(ValueError):
                BookPassages.bind(self.request.model_copy(update=change), self.source, 50, self.prior)
        self.source += " "
        with self.assertRaises(ValueError):
            self.bind()

    def test_quoted_counts_only_for_unambiguous_all_han_phrases(self):
        from app.workflows.continuity_sources import quoted_count_conflict
        for line in ("“林雯”两个字", "“本人到场确认”六个字", "“老厂区居民”这5个字",
                     "“先做，再查”四个字", "“旧约”另加五个字", "“A区”一个字"):
            self.assertIsNone(quoted_count_conflict(line))
        self.assertEqual(quoted_count_conflict("第一行\n\n“老厂区居民”四个字"),
                         {"paragraph": 2, "excerpt": "“老厂区居民”四个字", "stated": 4, "actual": 5})
        self.assertEqual(quoted_count_conflict("“本人到场确认”五个字")["actual"], 6)

    def test_count_before_a_complete_inscription_or_quotation(self):
        from app.workflows.continuity_sources import quoted_count_conflict

        for line, excerpt, stated, actual in (
            ("戏牌上就两个字：陈守山。", "两个字：陈守山", 2, 3),
            ("“主顾认的就那六个字——‘绘景陈守山’。人家掏钱上楼。”", "六个字——‘绘景陈守山’", 6, 5),
            ("纸上写了3个字：“回家”。", "3个字：“回家”", 3, 2),
        ):
            with self.subTest(line=line):
                self.assertEqual(quoted_count_conflict("头一行\n\n" + line),
                                 {"paragraph": 2, "excerpt": excerpt, "stated": stated, "actual": actual})
        for line in (
            "牌上就三个字：陈守山。", "只认这五个字——‘绘景陈守山’。", "还是那六个字。",
            "最后两个字：他想不起来了。", "她写了两个字：“山”和“水”。", "两个字：“山”、“川”。",
            "只剩两个字：一、二。", "他只写了两个字：“明天？”", "十六个字——‘甲乙丙丁’。",
            "两三个字：“明天”。", "就两个字：陈守山，倒着写。", "就两个字：A组。",
        ):
            with self.subTest(line=line):
                self.assertIsNone(quoted_count_conflict(line))

    def test_rejects_duplicate_extra_wrong_or_unusable_edits(self):
        edit = self.bind()
        for reply in ('{}', '{"2":"甲","2":"乙"}', '{"1":"甲","2":"乙"}', '{"2":null}', '{"2":"短"}',
                      '{"2":"登记的是听证室，四点到六点。"}', '{"2":"“登记的是听证室，晚上七点到八点。"}',
                      json.dumps({"2": "甲"*60}), self.reply + "附言"):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                edit.apply(reply)

    def test_reconstruct_only_omits_the_defective_source_in_the_writer_prompt(self):
        span = self.request.metadata[PASSAGES]["spans"][0]
        span.update(reconstruct=True, excluded=[])
        edit = self.bind()
        prompt = edit.instruction("核对时段")
        self.assertNotIn("四点到六点", prompt)
        self.assertIn("次晨她推开门。", prompt)
        self.assertIn("窗外最后一班车", prompt)
        with self.assertRaises(ValueError):
            edit.apply(json.dumps({"2": self.source.splitlines()[2]}))
        self.assertEqual(edit.apply(self.reply)[0], self.source.replace("四点到六点", "晚上七点到八点"))

    def test_protected_paragraph_cannot_be_copied_into_a_slot(self):
        with self.assertRaisesRegex(ValueError, "Invalid prose replacement"):
            self.bind().apply(json.dumps({"2": self.source.splitlines()[-1]}))

    def test_neighboring_question_can_be_answered_but_not_duplicated(self):
        from app.workflows.book_passages import _echo
        self.assertTrue(_echo("她问：“明天到场几个？”\n", "\n她说：“明天到场几个人？”"))
        self.assertFalse(_echo("她问：“明天到场几个？”", "“到场的有四个人。”"))
        self.assertFalse(_echo("她问：“明天到场几个？”", "“后天到场几个？”"))

    def test_locked_clock_is_highlighted_in_the_writer_prompt_without_superseded_times(self):
        self.source = self.source.replace("次晨她推开门。", "要赶两点那趟。")
        digest = hashlib.sha256(self.source.encode()).hexdigest()
        self.request.metadata["source_content_hash"] = digest
        self.request.metadata[PASSAGES]["sha256"] = digest
        prompt = self.bind().instruction("核验")
        times = prompt.split("只读段的既定时刻")[1]
        self.assertIn("赶两点那趟", times)
        self.assertNotIn("四点到六点", times)

    def test_public_operation_cannot_satisfy_hidden_operation_but_audibility_is_allowed(self):
        from app.workflows.continuity_sources import visible_operation_conflict
        beats = ["由她带自己的手机、在众人视线之外播放约定片段。"]
        text = "她停住。\n\n“明天我自己带手机。在众人看得见的地方，我自己按。声音能传到席上。”"
        self.assertEqual(visible_operation_conflict(beats, text),
                         (beats[0], {"paragraph": 2, "excerpt": text.splitlines()[-1]}))
        self.assertIsNone(visible_operation_conflict(["将手机放在桌上。"], text))
        observed = "她按着布袋，没往外拿。“我自己带手机，在里头众人看得见的地方，我自己按。只放一遍。”"
        self.assertIsNotNone(visible_operation_conflict(beats, observed))
        for phrase in ("在众人视线之外", "在众人看不见的地方", "不能在大家看得见的地方",
                       "别在旁人看得见的地方", "在众人听得见的地方"):
            self.assertIsNone(visible_operation_conflict(beats, text.replace("在众人看得见的地方", phrase)))
        self.assertIsNone(visible_operation_conflict(beats, text.replace("自己按。", "自己按吗？")))

    async def test_delivery_reconstructs_a_rewrite_only_from_verified_historical_versions(self):
        from app.release_engineering.edition_quality import verify_steps

        model = "deepseek-test"
        _, wf = self.workflow([make_result(agent="rewrite", content=self.reply),
                               make_result(agent="review", content=review_json(approved=True))])
        result = (await wf.run(self.request)).model_dump(mode="json")
        request = self.request.model_dump(mode="json")
        request.update(model=model, chapter_plan_id="p", chapter_plan_revision=1)
        request["metadata"].update(source_manuscript_chapter_id="m", source_accepted_revision=1,
                                   book_revision_parent_sha256="1" * 64)
        result["metadata"].update(request["metadata"])
        result["metadata"].update(chapter_number=2, target_word_count=50, chapter_plan_id="p",
                                  chapter_plan_revision=1)
        for step in result["workflow_steps"]:
            step.update(provider="deepseek", model=model)
        run = dict(request=request, result=result, latest_content=result["final_content"],
                   run_id="edited", root_run_id="edited", parent_run_id=None,
                   novel_id=request["novel_id"], user_id=request["user_id"], workflow_type="chapter_production")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE workflow_runs(run_id, novel_id, user_id, execution_status, workflow_status, "
                   "quality_gate_passed, latest_content, result_json)")
        db.execute("CREATE TABLE workflow_chapter_versions(run_id, content, content_hash)")
        for i, (number, text) in enumerate((*self.prior, (2, self.source), (1, "后续版本"))):
            db.execute("INSERT INTO workflow_runs VALUES(?,?,?,'succeeded','completed',1,?,?)",
                       (i, run["novel_id"], run["user_id"], text,
                        json.dumps(dict(metadata=dict(chapter_number=number), final_content=text))))
            db.execute("INSERT INTO workflow_chapter_versions VALUES(?,?,?)",
                       (i, text, hashlib.sha256(text.encode()).hexdigest()))

        def replay(value):
            return verify_steps(value, model, conn=db, unique_keys=dict)

        self.assertEqual(replay(run), "rewrite")
        for key in ("task", "raw", "draft", "provider", "prior", "review"):
            changed = copy.deepcopy(run)
            step, last = changed["result"]["workflow_steps"]
            if key == "task":
                changed["request"]["metadata"]["book_revision_task_id"] = "other"
            elif key == "raw":
                step["metadata"]["raw_selection"] = self.reply.replace("七点", "九点")
            elif key == "draft":
                changed["result"]["draft"] += "。"
            elif key == "provider":
                step["provider"] = "other"
            elif key == "prior":
                step["metadata"]["book_edit_audit"]["prior_sha256"] = {}
            else:
                last["success"] = False
            with self.subTest(key=key), self.assertRaises((KeyError, RuntimeError, ValueError)):
                replay(changed)
        for i in (0, 1):
            db.execute("UPDATE workflow_runs SET quality_gate_passed=0 WHERE run_id=?", (i,))
            with self.assertRaisesRegex(ValueError, "Missing original text"):
                replay(run)
            db.execute("UPDATE workflow_runs SET quality_gate_passed=1 WHERE run_id=?", (i,))

    async def test_review_gets_whole_candidate_replay_is_byte_exact_and_source_bound(self):
        manager, wf = self.workflow([make_result(agent="rewrite", content=self.reply),
                                     make_result(agent="review", content=review_json(approved=True))])
        result = await wf.run(self.request)
        self.assertTrue(result.quality_gate_passed, result.model_dump())
        expected = self.source.replace("四点到六点", "晚上七点到八点")
        self.assertEqual(result.final_content, expected)
        rewrite, review = [c.kwargs["context"] for c in manager.execute.await_args_list]
        self.assertEqual(rewrite.response_format, "json_object")
        self.assertIn("恢复已登记时段", rewrite.instruction)
        frames = [json.loads(line) for line in rewrite.instruction.splitlines()
                  if line.startswith('{"只读') or line.startswith('{"待写')]
        before, replacement, after = frames
        self.assertEqual(before["只读，系统已保留"], "次晨她推开门。")
        self.assertEqual(replacement["待写键"], "2")
        self.assertEqual(replacement["仅替换本框中的原稿"], self.source.splitlines()[2])
        self.assertIn("窗外最后一班车", after["只读，系统已保留"])
        self.assertIn(expected, review.instruction)
        for context in (rewrite, review):
            evidence = "\n".join(m.content for m in context.messages)
            self.assertIn("她走到车站。", evidence)
            self.assertIn("ADJACENT_SCHEDULES", evidence)
            self.assertNotIn("四点到六点", evidence)
        run = {"latest_content": expected, "result": result.model_dump(mode="json")}
        self.bind().replay(run)
        for key in ("latest", "raw", "review", "prior", "candidate", "spec"):
            changed = copy.deepcopy(run)
            steps = changed["result"]["workflow_steps"]
            if key == "latest":
                changed["latest_content"] += "改"
            if key == "raw":
                steps[0]["metadata"]["raw_selection"] = self.reply.replace("七", "八")
            if key == "review":
                steps.pop()
            if key == "prior":
                steps[0]["metadata"]["book_edit_audit"]["prior_sha256"] = {}
            if key == "candidate":
                changed["result"]["final_content"] = "改"
            if key == "spec":
                steps[0]["metadata"]["book_edit_audit"]["spec_sha256"] = "0"*64
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.bind().replay(changed)

    async def test_bad_envelope_or_failed_review_never_falls_back_to_regeneration(self):
        for reply, reason, count in ((self.reply, "length", 1), ("{}", "stop", 1), (self.reply, "stop", 2)):
            manager, wf = self.workflow([make_result(agent="rewrite", content=reply, finish_reason=reason),
                                         make_result(agent="review", content=review_json(approved=False))])
            result = await wf.run(self.request)
            self.assertFalse(result.quality_gate_passed)
            self.assertEqual(manager.execute.await_count, count)
            self.assertEqual(result.workflow_steps[0].metadata["raw_selection"], reply)
            if count == 1:
                self.assertFalse(result.final_content)
                self.assertEqual(result.metadata["termination_reason"], "book_passages_failed")

    async def test_scoped_supplement_is_opt_in_and_replayed_before_import(self):
        short = '{"2":"太短。"}'
        self.assertFalse(self.bind().supplement_instruction(short))
        self.request.metadata[PASSAGES]["supplement_once"] = True
        edit = self.bind()
        self.assertFalse(edit.supplement_instruction(self.reply))
        with self.assertRaises(ValueError):
            edit.apply(self.reply, self.reply)
        with self.assertRaises(ValueError):
            edit.apply(short, '{"1":"改到其他段落了。"}')
        manager, wf = self.workflow([make_result(agent="rewrite", content=short),
                                    make_result(agent="rewrite", content=self.reply),
                                    make_result(agent="review", content=review_json(approved=True))])
        result = await wf.run(self.request)
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual([s.attempt_index for s in result.workflow_steps], [1, 2, 1])
        self.assertIn("唯一一次局部补写", manager.execute.await_args_list[1].kwargs["context"].instruction)
        run = {"latest_content": result.final_content, "result": result.model_dump(mode="json")}
        edit.replay(run)
        run["result"]["workflow_steps"].pop(0)
        with self.assertRaises(ValueError):
            edit.replay(run)

    async def test_retention_uses_only_replayed_model_values_and_excludes_them_from_new_calls(self):
        from app.workflows.length_edit import result_digest
        request = self.request
        spec = request.metadata[PASSAGES]
        spec["spans"].insert(0, {"start": 1, "end": 1, "aim": 8, "objective": "明确次日时点"})
        reply = json.dumps({"1": "次日清晨，她推开门。", **json.loads(self.reply)}, ensure_ascii=False)
        manager, wf = self.workflow([make_result(agent="rewrite", content=reply),
                                    make_result(agent="review", content=review_json(approved=True))])
        result = await wf.run(request)
        self.assertTrue(result.quality_gate_passed)
        previous = dict(run_id="old", novel_id=request.novel_id, workflow_type="chapter_production",
                        workflow_status="completed", execution_status="succeeded", quality_gate_passed=True,
                        request=request.model_dump(mode="json"), result=result.model_dump(mode="json"),
                        latest_content=result.final_content)
        spec["retain"] = {"run_id": "old", "result_sha256": result_digest(previous["result"]), "starts": [2]}

        def bind(run):
            return BookPassages.bind(request, self.source, 50, self.prior, get_run=lambda _: run)

        edit = bind(previous)
        self.assertEqual(edit.retained, json.loads(self.reply))
        self.assertIn("晚上七点到八点", edit.instruction("核实"))
        self.assertNotIn("四点到六点", edit.instruction("核实"))
        with self.assertRaises(ValueError):
            edit.apply(reply)
        text, _ = edit.apply('{"1":"次日晨，她才推开门。"}')
        self.assertIn("晚上七点到八点", text)
        for change in ({"run_id": "other"}, {"novel_id": "other"}, {"quality_gate_passed": False},
                       {"latest_content": "tampered"}, {"execution_status": "failed"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                bind({**previous, **change})
        spec["spans"][1]["objective"] = "改成另一个场次"
        with self.assertRaises(ValueError):
            bind(previous)

    async def test_short_supplement_or_invalid_initial_reply_does_not_buy_more_calls(self):
        self.request.metadata[PASSAGES]["supplement_once"] = True
        for reply, count in (('{"2":"太短。"}', 2), ('{"2":false}', 1)):
            manager, wf = self.workflow([make_result(agent="rewrite", content=reply),
                                         make_result(agent="rewrite", content='{"2":"还是短。"}')])
            result = await wf.run(self.request)
            self.assertFalse(result.quality_gate_passed)
            self.assertEqual(manager.execute.await_count, count)
