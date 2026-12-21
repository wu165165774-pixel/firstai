from __future__ import annotations

import copy
import json
import os
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from scripts import r8_autobook as auto
from scripts import r8_author_design as design
from scripts.r8_autobook_status import inspect_book
from scripts import audit_blueprint_plan_deepseek as audit
from scripts.prepare_r8_isolated_book import parse_author_brief
from scripts.r8_blueprint_evidence import save_edition_evidence
from scripts.r8_fixed_brief_policy import (
    build_arc_instruction, build_blueprint_instruction, build_chapter_plan_instruction,
    build_edition_instruction,
)


class AuthorDesignTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.brief = {
            "novel_id": "book", "premise": "请自行创作失踪者的身份，在作者层先确定答案。",
            "constraints": ["必须出现海岸"],
            "additional_requirements": ["在作者层写明人物身份。", "在作者层决定离开的原因。"],
        }
        self.data = {
            "cast": [{"name": "陆沙", "role": "报务员"}],
            "answers": [{"requirement_id": "REQ-002", "hidden_truth": "失踪者是报务员陆沙。"},
                        {"requirement_id": "REQ-003", "hidden_truth": "陆沙为求学离开。"}],
        }
        self.scope = {"author_design_version": 2, "model": "deepseek-flash"}

    async def test_design_call_and_replay_are_scoped_to_the_original_commission(self):
        response = SimpleNamespace(content=json.dumps(self.data), provider="deepseek",
                                   model=self.scope["model"], finish_reason="stop",
                                   usage=None, latency_ms=14)
        manager = SimpleNamespace(execute=AsyncMock(return_value=response))
        audit = await design.propose(self.brief, "user", self.scope["model"], manager,
                                     version=2, history=[])
        audit["stage_attempt"] = 1
        ctx = manager.execute.await_args.kwargs["context"]
        self.assertEqual(manager.execute.await_count, 1)
        self.assertEqual(ctx.provider, "deepseek")
        self.assertEqual((ctx.reasoning_effort, ctx.max_tokens), ("medium", 16000))
        self.assertFalse(ctx.use_memory or ctx.use_canon)
        self.assertIn("REQ-003", ctx.instruction)
        self.assertNotIn("小名", ctx.instruction)
        self.assertNotIn("画作", ctx.instruction)
        self.assertEqual(design.replay(self.brief, self.scope["model"], audit), self.data)
        evidence = {"author_design_calls": [audit]}
        result = {"metadata": {"author_design_sha256": auto.digest(response.content.encode())}}
        design.check_binding(self.scope, evidence, self.brief, result)
        previous = {**audit, "finish_reason": "length", "content": "", "output_sha256": auto.digest(b"")}
        retry = await design.propose(self.brief, "user", self.scope["model"], manager,
                                     version=2, history=[previous])
        retry["stage_attempt"] = 2
        self.assertEqual((retry["reasoning_effort"], retry["max_tokens"]), ("none", 6500))
        design.check_binding(self.scope, {"author_design_calls": [previous, retry]}, self.brief, result)
        for bad in ({"reasoning_effort": "medium"}, {"max_tokens": 16000}, {"stage_attempt": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                design.check_binding(self.scope, {"author_design_calls": [previous, {**retry, **bad}]},
                                     self.brief, result)
        with self.assertRaisesRegex(ValueError, "both reasoning modes"):
            await design.propose(self.brief, "user", self.scope["model"], manager,
                                 version=2, history=[previous, {**retry, "finish_reason": "length"}])
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(design.generation_settings(1, [previous]), {"max_tokens": 6500, "reasoning_effort": "medium"})
        design.check_binding({}, {}, self.brief, {})
        with self.assertRaises(ValueError):
            design.check_binding(self.scope, evidence, self.brief, {})
        with self.assertRaises(ValueError):
            design.check_binding(self.scope, {}, self.brief, result)
        with self.assertRaises(ValueError):
            design.check_binding(self.scope, evidence, {**self.brief, "premise": "换书"}, result)
        for key in ("version", "provider", "model", "content", "prompt_sha256", "output_sha256", "finish_reason"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                design.replay(self.brief, self.scope["model"], {**audit, key: "changed"})
        for body in (
            '{"cast":[],"cast":[],"answers":[]}',
            json.dumps({**self.data, "answers": self.data["answers"][:1]}),
            json.dumps({**self.data, "answers": self.data["answers"][::-1]}),
            json.dumps({**self.data, "cast": self.data["cast"] * 2}),
            json.dumps({**self.data, "answers": [self.data["answers"][0]] * 2}),
            json.dumps({**self.data, "decision": "pass"}),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                design.replay(self.brief, self.scope["model"], {
                    **audit, "content": body, "output_sha256": auto.digest(body.encode()),
                })

    def test_live_listener_and_caller_must_not_be_the_deceased_speaker(self):
        source = {**self.brief, "additional_requirements": [
            "在作者层解决台上叫错小名的原因，亡夫和持有人是两个不同的具名人物。听者听见自己的记忆。",
            "在作者层交代画作来历。",
        ]}
        roles = {"listener": "安宁", "late_husband": "陆山", "past_speaker": "陆山",
                 "live_caller": "安宁", "bearer": "苏鹤", "wrong_recipient": "陆山"}
        prompt = design.instruction(source, 3)
        self.assertNotIn("memory_scene", prompt)
        self.assertIn("memory_roles", prompt)
        self.assertNotIn("memory_roles", design.instruction(source, 2))
        self.assertNotIn("memory_roles", design.instruction(self.brief))
        self.assertEqual(design.generation_settings(3, []), {"reasoning_effort": "none", "max_tokens": 6500})
        with self.assertRaisesRegex(ValueError, "truncated"):
            design.generation_settings(3, [{"finish_reason": "length"}])
        def verify(mapping):
            content = json.dumps({**self.data, "cast": [
                {"name": name, "role": "成员"} for name in ("安宁", "陆山", "苏鹤")
            ], "memory_roles": mapping})
            return design.replay(source, self.scope["model"], {
                "version": 3, "content": content, "output_sha256": auto.digest(content.encode()),
                "provider": "deepseek", "model": self.scope["model"], "finish_reason": "stop",
                "prompt_sha256": auto.digest(prompt.encode()),
            })
        self.assertEqual(verify(roles)["memory_roles"], roles)
        for field, name in (("listener", "陆山"), ("live_caller", "陆山"), ("bearer", "陆山"),
                            ("past_speaker", "苏鹤"), ("wrong_recipient", "苏鹤"), ("listener", "未登记")):
            with self.subTest(field=field, name=name), self.assertRaises(ValueError):
                verify({**roles, field: name})

    def test_memory_scene_requires_onsite_origin_and_verbatim_answer_in_v4(self):
        source = {**self.brief, "premise": (
            "请自行创作叫错小名的缘故，在作者层先确定答案。她画了一段故乡的石阶，台下竟传来一声小名。"
            "认出画中地方时，会听见自己在那里听过的一句话。"
        ), "additional_requirements": [
            "在作者层解决台上叫错小名的原因，亡夫和持有人是两个不同的具名人物。听者听见自己的记忆。",
            "在作者层交代画作来历。",
        ]}
        roles = {"listener": "安宁", "late_husband": "陆山", "past_speaker": "陆山",
                 "live_caller": "安宁", "bearer": "苏鹤", "wrong_recipient": "刘松"}
        scene = {"place": "南街石阶", "nickname": "小鹤", "past_line": "小鹤，慢些。", "live_line": "小鹤，快跑！"}
        truth = "安宁当年在南街石阶亲耳听见陆山对苏鹤说“小鹤，慢些。”当晚她在台下朝刘松喊“小鹤，快跑！”"
        data = {"cast": [{"name": name, "role": "成员"} for name in sorted(set(roles.values()))],
                "memory_roles": roles, "memory_scene": scene, "answers": [
                    {"requirement_id": "REQ-002", "hidden_truth": truth}, self.data["answers"][1],
                ]}
        prompt = design.instruction(source, 4)
        self.assertIn("memory_scene", prompt)
        self.assertIn("所绘实地是“石阶”", prompt)
        self.assertIn("活人在台下", prompt)
        self.assertNotIn("memory_scene", design.instruction(self.brief, 4))
        scope = {**self.scope, "author_design_version": 4}

        def evidence(payload):
            content = json.dumps(payload)
            return {"author_design_calls": [{
                "version": 4, "stage_attempt": 1, "content": content, "output_sha256": auto.digest(content.encode()),
                "provider": "deepseek", "model": scope["model"], "finish_reason": "stop",
                "prompt_sha256": auto.digest(prompt.encode()), **design.generation_settings(4, []),
            }]}

        saved = evidence(data)
        meta = {"author_design_sha256": auto.digest(json.dumps(data).encode())}
        design.check_binding(scope, saved, source, {"metadata": {**meta, "initial_reasoning_effort": "none"}})
        for extra in ({}, {"initial_reasoning_effort": "medium"}):
            with self.assertRaisesRegex(ValueError, "initial reasoning"):
                design.check_binding(scope, saved, source, {"metadata": {**meta, **extra}})
        for remove in ("安宁", "刘松", "南街石阶", "慢些", "快跑"):
            changed = copy.deepcopy(data)
            changed["answers"][0]["hidden_truth"] = truth.replace(remove, "")
            with self.subTest(remove=remove), self.assertRaisesRegex(ValueError, "omits"):
                design.required_digest(scope, evidence(changed), source)
        changed = copy.deepcopy(data)
        changed["memory_scene"]["place"] = "戏楼后台"
        changed["answers"][0]["hidden_truth"] = truth.replace("南街石阶", "戏楼后台")
        with self.assertRaisesRegex(ValueError, "place depicted"):
            design.required_digest(scope, evidence(changed), source)
        for patch in ({"nickname": "小安"}, {"place": ""}, {"past_line": 1}, {"extra": "x"}):
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, "memory scene"):
                design.required_digest(scope, evidence({**data, "memory_scene": {**scene, **patch}}), source)

    async def test_design_retry_uses_only_recomputed_failure_classes_and_replays_each_request(self):
        scope = {**self.scope, "author_design_version": 5}
        manager = SimpleNamespace(execute=AsyncMock())
        history = []
        for attempt, content in enumerate(('{"cast":["废弃内容不得带入"]}', json.dumps(self.data),
                                           json.dumps(self.data)), 1):
            manager.execute.return_value = SimpleNamespace(
                provider="deepseek", model=scope["model"], content=content,
                usage=None, latency_ms=7, finish_reason="stop",
            )
            call = await design.propose(self.brief, "user", scope["model"], manager,
                                        version=5, history=history)
            prompt = manager.execute.await_args.kwargs["context"].instruction
            self.assertNotIn("废弃内容不得带入", prompt)
            self.assertNotIn("小名", prompt)
            self.assertEqual("前稿结构不完整" in prompt, attempt >= 2)
            self.assertEqual("设定阶段仍未通过" in prompt, attempt == 3)
            if attempt == 1:
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    design.replay(self.brief, scope["model"], call)
            else:
                self.assertEqual(design.replay(self.brief, scope["model"], call, history=history), self.data)
                with self.assertRaisesRegex(ValueError, "Unverified"):
                    design.replay(self.brief, scope["model"], call)
            history.append(dict(call, stage_attempt=attempt))
        self.assertEqual(len({a["prompt_sha256"] for a in history}), 3)
        self.assertEqual(design.required_digest(scope, {"author_design_calls": history}, self.brief),
                         history[-1]["output_sha256"])
        self.assertEqual(design.instruction(self.brief, 4, history=history), design.instruction(self.brief, 4))
        bad = copy.deepcopy(history)
        bad[1]["prompt_sha256"] = history[0]["prompt_sha256"]
        with self.assertRaisesRegex(ValueError, "Changed"):
            design.required_digest(scope, {"author_design_calls": bad}, self.brief)

    def test_credit_timeline_only_when_both_decisions_are_commissioned(self):
        brief = {**self.brief, "additional_requirements": [
            "在作者层写明画作由谁决定只署一个人的名。", "在作者层决定离开的原因。",
        ]}
        ending = {"ending": "交代主人公决定在新戏上署谁的名字，付出什么代价。"}
        source = {**brief, "style_guide": ending}
        for unrelated in (brief, self.brief, {**self.brief, "style_guide": ending}):
            self.assertNotIn("credit_timeline", design.instruction(unrelated, 8))
        self.assertNotIn("credit_timeline", design.instruction(source, 7))
        self.assertIn("credit_timeline", design.instruction(source, 8))
        self.assertIn("credit_timeline", design.instruction({**brief, "ending_constraint": ending["ending"]}, 8))
        credit = {"past": "原作只署师父。", "opening": "陆沙想在新作上署名。", "ending": "陆沙选择联署。"}
        body = {**self.data, "credit_timeline": credit}
        def audit(payload, version=8):
            raw = json.dumps(payload)
            return {"content": raw, "version": version, "provider": "deepseek",
                    "model": self.scope["model"], "finish_reason": "stop",
                    "prompt_sha256": auto.digest(design.instruction(source, version).encode()),
                    "output_sha256": auto.digest(raw.encode())}
        self.assertEqual(design.replay(source, self.scope["model"], audit(body)), body)
        self.assertEqual(design.replay(source, self.scope["model"], audit(self.data, 7)), self.data)
        for bad in (None, {}, dict(credit, ending=" "), dict(credit, past=credit["opening"]),
                    dict(credit, past=True), dict(credit, extra="extra")):
            previous = audit({**body, "credit_timeline": bad})
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Incomplete credit"):
                design.replay(source, self.scope["model"], previous)
            prompt = design.instruction(source, 8, history=[previous])
            self.assertIn("署名三项", prompt)
            self.assertNotIn("陆沙", prompt)

    def test_credit_opening_preserves_known_audience_without_deciding_the_old_signature(self):
        brief = {**self.brief, "premise": "陆沙在幕后画了七年，台下只记得她师父的名字。",
                 "pov_strategy": "第三人称限知，跟随陆沙。",
                 "additional_requirements": [
                     "在作者层写明画作由谁决定只署一个人的名。", "在作者层决定离开的原因。",
                 ], "style_guide": {"structure": "请自行创作画作来历，在作者层先想清答案。",
                                    "ending": "交代主人公决定在新戏上署谁的名字。"}}
        credit = {"past": "旧画署陆沙的名。", "opening": "外界只记得陆沙的名字，旧事不为人知。",
                  "ending": "陆沙决定联署。"}

        def audit(opening, version, source):
            raw = json.dumps({**self.data, "credit_timeline": dict(credit, opening=opening)})
            return dict(version=version, provider="deepseek", model=self.scope["model"], finish_reason="stop",
                        prompt_sha256=auto.digest(design.instruction(source, version).encode()),
                        content=raw, output_sha256=auto.digest(raw.encode()))

        def replay(opening, version=15, source=brief):
            return design.replay(source, self.scope["model"], audit(opening, version, source))

        bad = credit["opening"]
        self.assertEqual(replay(bad, 14)["credit_timeline"], credit)
        for text in (bad, "开篇，观众只记得陆沙。", "陆沙还不知情。台下只记得陆沙的名字。"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "opening audience"):
                replay(text)
        for text in ("台下只记得陆沙的师父。", "外界只记得陆沙的名字写在画上。",
                     "陆沙以为观众只记得陆沙。", "当年外界只记得陆沙，现在只记得师父。"):
            self.assertEqual(replay(text)["credit_timeline"]["past"], credit["past"])
        for other in (dict(brief, premise="陆沙在幕前。"), dict(brief, pov_strategy="多视角")):
            self.assertEqual(replay(bad, source=other)["credit_timeline"], credit)
        prompt = design.instruction(brief, 15, history=[audit(bad, 15, brief)])
        self.assertIn("前稿改变了开篇观众", prompt)
        self.assertNotIn("旧事不为人知", prompt)

    def test_memory_design_retry_explains_identity_and_place_without_repeating_rejected_answers(self):
        source = {**self.brief, "premise": (
            "请自行创作叫错小名的缘故，在作者层先确定答案。她画了一段故乡的石阶，台下传来一声小名。"
            "认出画中地方时，会听见自己在那里听过的一句话。"
        ), "additional_requirements": [
            "在作者层解决台上叫错小名的原因，亡夫和持有人是两个不同的具名人物。听者听见自己的记忆。",
            "在作者层交代画作来历。",
        ]}
        roles = {"listener": "春叶", "late_husband": "陆山", "past_speaker": "陆山",
                 "live_caller": "春叶", "bearer": "苏鹤", "wrong_recipient": "刘松"}
        scene = {"place": "故乡长街", "nickname": "小鹤", "past_line": "小鹤，慢些。", "live_line": "小鹤，快跑！"}
        body = {"cast": [{"name": n, "role": "成员"} for n in sorted(set(roles.values()))],
                "memory_roles": roles, "memory_scene": scene, "answers": [
                    {"requirement_id": "REQ-002", "hidden_truth": " ".join((*roles.values(), *scene.values()))},
                    self.data["answers"][1],
                ]}
        history = [{"version": 5, "content": json.dumps({**body, "memory_roles": dict(roles, bearer="陆山")})},
                   {"version": 5, "content": json.dumps(body)}]
        prompt = design.instruction(source, 5, history=history)
        self.assertIn("前稿人物身份冲突", prompt)
        self.assertIn("前稿的亲历地点", prompt)
        self.assertNotIn("春叶", prompt)
        self.assertNotIn("故乡长街", prompt)
        self.assertIn("若现场喊的是角色本来的名字", prompt)
        self.assertNotIn("前稿", design.instruction(source, 4, history=history))

    def test_audience_call_checks_explicit_attribution_without_requiring_a_prose_template(self):
        source = {**self.brief, "premise": (
            "请自行创作叫错小名的缘故，在作者层先确定答案。她画了一段故乡的石阶，台下传来一声小名。"
            "认出画中地方时，会听见自己在那里听过的一句话。"
        ), "additional_requirements": [
            "在作者层解决台上叫错小名的原因，亡夫和持有人是两个不同的具名人物。听者听见自己的记忆。",
            "在作者层交代画作来历。",
        ]}
        roles = {"listener": "春叶", "late_husband": "陆山", "past_speaker": "陆山",
                 "live_caller": "春叶", "bearer": "苏鹤", "wrong_recipient": "刘松"}
        scene = {"place": "南街石阶", "nickname": "小鹤", "past_line": "小鹤，慢些。", "live_line": "小鹤，快跑！"}
        past = "春叶在南街石阶亲耳听见陆山对苏鹤说：“小鹤，慢些。”"
        live = "春叶在台下对台上的刘松喊“小鹤，快跑！”"
        self.assertIn("从公开全名直接读出", design.instruction(source, 7))
        self.assertIn("保留简报指定的姓名", design.instruction(source, 7))
        self.assertIn("不让熟人突然认不出日常称呼", design.instruction(source, 7))
        self.assertNotIn("从公开全名直接读出", design.instruction(source, 6))
        self.assertEqual(design.instruction(self.brief, 7), design.instruction(self.brief, 6))

        def attempt(text, mapping=roles, version=6):
            content = json.dumps({
                "cast": [{"name": name, "role": "成员"} for name in sorted(set(roles.values()))],
                "memory_roles": mapping, "memory_scene": scene,
                "answers": [{"requirement_id": "REQ-002", "hidden_truth": text}, self.data["answers"][1]],
            }, ensure_ascii=False)
            return dict(version=version, provider="deepseek", model=self.scope["model"], finish_reason="stop",
                        prompt_sha256=auto.digest(design.instruction(source, version).encode()),
                        content=content, output_sha256=auto.digest(content.encode()))
        for truth in (past+live, past+"台上刘松刚露面，春叶在台下冲他喊“小鹤，快跑！”"):
            self.assertEqual(design.replay(source, self.scope["model"], attempt(truth))["memory_roles"], roles)
            current = attempt(truth, version=7)
            self.assertEqual(design.replay(source, self.scope["model"], current)["memory_scene"], scene)
            with self.assertRaises(ValueError):
                design.replay(source, self.scope["model"], dict(current, version=6))
        for truth in (
            "当年在南街石阶，陆山亲耳听见春叶对苏鹤说：“小鹤，慢些。”"+live,
            past.replace("春叶", "刘松")+live, past+"刘松上台，台上春叶喊“小鹤，快跑！”",
            past+"刘松在台上，春叶在台下对苏鹤喊“小鹤，快跑！”",
            past+"春叶在台下，苏鹤在台下对刘松喊“小鹤，快跑！”",
        ):
            with self.subTest(truth=truth):
                bad = attempt(truth)
                with self.assertRaisesRegex(ValueError, "attribution"):
                    design.replay(source, self.scope["model"], bad)
                self.assertEqual(design.replay(source, self.scope["model"], attempt(truth, version=5))["memory_scene"], scene)
                retry = design.instruction(source, 6, history=[bad])
                self.assertIn("前稿原话与角色表冲突", retry)
                self.assertNotIn("春叶", retry)
        for name in ("陆山", "春叶"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Conflicting"):
                design.replay(source, self.scope["model"], attempt(past+live, dict(roles, wrong_recipient=name)))

        denial = "春叶知道渡船的安排，但不知苏鹤的小名与当年石阶上的原话。"
        legacy = attempt(denial + past + live, version=8)
        self.assertEqual(design.replay(source, self.scope["model"], legacy)["memory_roles"], roles)
        conflict = attempt(denial + past + live, version=9)
        with self.assertRaisesRegex(ValueError, "listener"):
            design.replay(source, self.scope["model"], conflict)
        retry = design.instruction(source, 9, history=[conflict])
        self.assertIn("前稿否定了听者的亲历", retry)
        self.assertNotIn("春叶", retry)
        self.assertNotIn("听者本已亲耳听过", design.instruction(source, 8))
        self.assertIn("听者本已亲耳听过", design.instruction(source, 9))
        for text in (denial.replace("春叶", "刘松"), "春叶不知道原话的用意。", "春叶未向刘松说出当年原话。"):
            current = attempt(text + past + live, version=9)
            self.assertEqual(design.replay(source, self.scope["model"], current)["memory_roles"], roles)

    def test_public_mistake_and_listener_recognition_have_separate_grounded_cues(self):
        source = {**self.brief, "premise": (
            "请自行创作叫错小名的缘故，在作者层先确定答案。她画了一段故乡的石阶，台下传来一声小名。"
            "认出画中地方时，会听见自己在那里听过的一句话。"
        ), "additional_requirements": [
            "在作者层解决台上叫错小名的原因，亡夫和持有人是两个不同的具名人物。听者听见自己的记忆。",
            "在作者层交代画作来历。",
        ]}
        roles = dict(listener="春叶", late_husband="陆山", past_speaker="陆山",
                     live_caller="王平", bearer="苏鹤", wrong_recipient="刘松")
        scene = dict(place="南街石阶", nickname="小鹤", past_line="小鹤，慢些。", live_line="小鹤，快跑！")
        cues = dict(mistake_cue="王平只看见苏鹤常戴的帽子", recognition_cue="春叶看清了刘松的脸")
        truth = ("春叶在南街石阶亲耳听见陆山对苏鹤说“小鹤，慢些。”王平在台下对台上的刘松喊“小鹤，快跑！”"
                 "王平只看见苏鹤常戴的帽子，春叶看清了刘松的脸。")

        def make_record(version, details, text=truth):
            data = dict(cast=[dict(name=n, role="成员") for n in sorted(set(roles.values()))],
                        memory_roles=roles, memory_scene=dict(scene, **details),
                        answers=[dict(requirement_id="REQ-002", hidden_truth=text), self.data["answers"][1]])
            raw = json.dumps(data, ensure_ascii=False)
            return dict(version=version, provider="deepseek", model=self.scope["model"], finish_reason="stop",
                        prompt_sha256=auto.digest(design.instruction(source, version).encode()),
                        content=raw, output_sha256=auto.digest(raw.encode()))

        original = make_record(9, {})
        current = make_record(10, cues)
        self.assertEqual(design.VERSION, 17)
        self.assertNotEqual(current["prompt_sha256"], original["prompt_sha256"])
        self.assertEqual(design.replay(source, self.scope["model"], original)["memory_scene"], scene)
        self.assertEqual(design.replay(source, self.scope["model"], current)["memory_scene"], dict(scene, **cues))
        original_requirement = source["additional_requirements"][0]
        source["additional_requirements"][0] += "列出他与春叶亡夫、馆主的关系。"
        try:
            old = make_record(15, cues)
            self.assertEqual(design.replay(source, self.scope["model"], old)["memory_roles"], roles)
            incomplete = make_record(16, cues, truth + "苏鹤与陆山同村。陆山与馆主王平无涉。")
            with self.assertRaisesRegex(ValueError, "bearer relationships"):
                design.replay(source, self.scope["model"], incomplete)
            retry_note = design.instruction(source, 16, history=[incomplete])
            self.assertIn("持有人与馆主", retry_note)
            self.assertNotIn("苏鹤", retry_note)
            for pair in ("苏鹤与馆主王平素不相识。", "苏鹤就是馆主。"):
                verified = make_record(16, cues, truth + "苏鹤与陆山同村。" + pair)
                self.assertEqual(design.replay(source, self.scope["model"], verified)["memory_roles"], roles)
            with self.assertRaisesRegex(ValueError, "bearer relationships"):
                design.replay(source, self.scope["model"], make_record(16, cues, truth + "苏鹤与馆主王平同村。"))
            identity_only = "苏鹤与陆山是两个不同的人。苏鹤与馆主王平同村。"
            with self.assertRaisesRegex(ValueError, "bearer relationships"):
                design.replay(source, self.scope["model"], make_record(16, cues, truth + identity_only))
            for version, role, valid in (
                (16, "海滨馆馆主，苏鹤的师兄。", False),
                (17, "海滨馆馆主，苏鹤的师兄。", True),
                (17, "海滨馆馆主的亲人", False),
                (17, "苏鹤的师父是海滨馆馆主。", False),
                (17, "与海滨馆馆主相识。", False),
                (17, "不是海滨馆馆主。", False),
            ):
                audit = make_record(version, cues, truth + "苏鹤与陆山同村。苏鹤与王平是师兄弟。")
                body = json.loads(audit["content"])
                next(p for p in body["cast"] if p["name"] == "王平")["role"] = role
                audit["content"] = json.dumps(body, ensure_ascii=False)
                audit["output_sha256"] = auto.digest(audit["content"].encode())
                with self.subTest(version=version, role=role):
                    if valid:
                        self.assertEqual(design.replay(source, self.scope["model"], audit)["memory_roles"], roles)
                    else:
                        with self.assertRaisesRegex(ValueError, "bearer relationships"):
                            design.replay(source, self.scope["model"], audit)
        finally:
            source["additional_requirements"][0] = original_requirement
        with self.assertRaisesRegex(ValueError, "Unverified"):
            design.replay(source, self.scope["model"], dict(original, version=10))
        for row in (make_record(10, {}), make_record(10, dict(cues, recognition_cue=" ")),
                    make_record(10, dict(cues, recognition_cue=cues["mistake_cue"] + "。")),
                    make_record(10, cues, truth.replace(cues["recognition_cue"], "春叶知道叫错了"))):
            with self.subTest(row=row), self.assertRaises(ValueError):
                design.replay(source, self.scope["model"], row)
        retry = design.instruction(source, 10, history=[make_record(10, {})])
        self.assertIn("误认与辨认", retry)
        self.assertNotIn("苏鹤", retry)
        earlier = design.instruction(source, 10)
        latest = design.instruction(source, 11)
        self.assertLess(earlier.index('"memory_scene"'), earlier.index('"answers"'))
        self.assertLess(latest.index('"answers"'), latest.index('"memory_scene"'))
        self.assertIn("从已写好的同一项 hidden_truth", latest)
        self.assertNotIn("先填各人姓名，再写两句原话，最后才写答案", latest)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            design.replay(source, self.scope["model"], dict(current, version=11))
        checked = design.replay(source, self.scope["model"], make_record(11, cues))
        self.assertEqual(checked["memory_scene"], dict(scene, **cues))
        current_prompt = design.instruction(source, 12)
        self.assertIn('"place":"画中地点"', latest)
        self.assertIn('"place":"石阶"', current_prompt)
        self.assertIn("索引不加画名", current_prompt)
        self.assertIn('"place":"渡口"', design.instruction(
            dict(source, premise=source["premise"].replace("石阶", "渡口")), 12,
        ))
        ambiguous = dict(source, premise=source["premise"] + "她又画了一座石桥。")
        self.assertEqual(design.instruction(ambiguous, 11), design.instruction(ambiguous, 12))
        self.assertEqual(
            design.replay(source, self.scope["model"], make_record(12, cues))["memory_scene"], checked["memory_scene"],
        )
        with self.assertRaisesRegex(ValueError, "Unverified"):
            design.replay(source, self.scope["model"], dict(make_record(11, cues), version=12))
        with self.assertRaisesRegex(ValueError, "omits"):
            design.replay(source, self.scope["model"], make_record(12, cues, truth.replace("南街石阶", "石阶")))
        with self.assertRaisesRegex(ValueError, "omits"):
            design.replay(source, self.scope["model"], make_record(11, dict(cues, mistake_cue="另一种说法")))
        self.assertEqual(design.instruction(self.brief, 9), design.instruction(self.brief, 10))
        private = dict(source, premise=source["premise"].replace("台下传来一声小名", "她想起一个小名"))
        self.assertEqual(design.instruction(private, 9), design.instruction(private, 10))
        self.assertEqual(design.instruction(private, 10), design.instruction(private, 11))
        self.assertEqual(design.instruction(private, 11), design.instruction(private, 12))
        self.assertEqual(design.instruction(private, 12), design.instruction(private, 13))
        self.assertEqual(design.instruction(private, 13), design.instruction(private, 14))
        assignment = design.instruction(source, 14)
        layout = json.loads(assignment.splitlines()[-1])
        self.assertEqual(list(layout)[:2], ["memory_roles", "cast"])
        self.assertEqual(list(layout["memory_roles"])[:3], ["bearer", "wrong_recipient", "late_husband"])
        self.assertIn("每人只写一次", assignment)
        self.assertIn("不可改姓", assignment)
        self.assertEqual(design.replay(source, self.scope["model"], make_record(14, cues))["memory_roles"], roles)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            design.replay(source, self.scope["model"], dict(make_record(13, cues), version=14))
        for duplicate in (True, False):
            bad = make_record(14, cues)
            body = json.loads(bad["content"])
            if duplicate:
                body["cast"].append(body["cast"][0])
            else:
                body["memory_roles"]["wrong_recipient"] = body["memory_roles"]["bearer"]
            bad["content"] = json.dumps(body, ensure_ascii=False)
            bad["output_sha256"] = auto.digest(bad["content"].encode())
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, "Ambiguous|Conflicting"):
                design.replay(source, self.scope["model"], bad)
            self.assertNotIn("春叶", design.instruction(source, 14, history=[bad]))
        compact = design.instruction(source, 13)
        self.assertLess(len(compact), len(current_prompt))
        template = json.loads(compact.splitlines()[-1])
        self.assertEqual(list(template["memory_roles"])[:2], ["late_husband", "bearer"])
        self.assertIn("与亡夫不同", template["memory_roles"]["bearer"])
        self.assertIn("台下喊话者", template["memory_roles"]["wrong_recipient"])
        self.assertEqual(template["memory_scene"]["place"], "石阶")
        self.assertEqual([a["requirement_id"] for a in template["answers"]], ["REQ-002", "REQ-003"])
        self.assertNotIn("credit_timeline", template)
        self.assertIn("私人记忆", compact)
        self.assertEqual(design.replay(source, self.scope["model"], make_record(13, cues))["memory_roles"], roles)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            design.replay(source, self.scope["model"], dict(make_record(12, cues), version=13))
        for change in (dict(bearer=roles["late_husband"]), dict(wrong_recipient=roles["live_caller"])):
            bad = make_record(13, cues)
            body = json.loads(bad["content"])
            body["memory_roles"].update(change)
            bad["content"] = json.dumps(body, ensure_ascii=False)
            bad["output_sha256"] = auto.digest(bad["content"].encode())
            with self.assertRaisesRegex(ValueError, "Conflicting author design memory roles"):
                design.replay(source, self.scope["model"], bad)
            retry = design.instruction(source, 13, history=[bad])
            self.assertIn("前稿人物身份冲突", retry)
            self.assertNotIn("春叶", retry)

    def test_no_answers_for_an_ordinary_brief_even_with_a_mystery_topic(self):
        with self.assertRaisesRegex(ValueError, "No explicit"):
            design.instruction({"premise": "调查旧画失踪的原因。"})

    def test_fourth_bible_success_keeps_the_reserved_first_outline_slot(self):
        state = {"events": []}
        numbers = design.stage_numbers(state, enabled=True)
        for i in range(1, 5):
            self.assertEqual(next(numbers), i)
            state["stage_attempts"] = i
            state["events"].append({"stage": "story_bible", "attempt": i,
                                    "status": "error" if i < 4 else "pending_novel_plan"})
        self.assertEqual(list(numbers), [5])
        self.assertEqual(list(design.stage_numbers(state, enabled=True)), [5])
        self.assertEqual(list(design.stage_numbers(state, enabled=False)), [])
        for change in ({"stage": "novel_plan"}, {"attempt": 3}, {"status": "error"}):
            history = state["events"][:-1] + [{**state["events"][-1], **change}]
            self.assertEqual(list(design.stage_numbers({**state, "events": history}, enabled=True)), [])
        state["stage_attempts"] = 5
        self.assertEqual(list(design.stage_numbers(state, enabled=True)), [])


    def test_repeated_novel_plan_rejections_can_use_one_verified_fifth_attempt(self):
        state = {
            "stage_attempts": 4,
            "events": [
                {"stage": "story_bible", "attempt": 1, "status": "error"},
                {"stage": "story_bible", "attempt": 2, "status": "pending_novel_plan"},
                {"stage": "novel_plan", "attempt": 3, "status": "error", "error": "gate 1"},
                {"stage": "novel_plan", "attempt": 4, "status": "error", "error": "gate 2"},
            ],
        }
        verified = []
        retry = lambda: verified.append(True) or True
        self.assertEqual(list(design.stage_numbers(state, enabled=True)), [])
        self.assertEqual(list(design.stage_numbers(state, enabled=False, novel_plan_retry=retry)), [5])
        self.assertEqual(list(design.stage_numbers(state, enabled=True, novel_plan_retry=retry)), [5])
        self.assertEqual(verified, [True, True])
        self.assertEqual(list(design.stage_numbers(state, enabled=True, novel_plan_retry=lambda: False)), [])
        for change in (
            {"stage": "story_bible"}, {"attempt": 3}, {"status": "pending_novel_plan"},
            {"provider_insufficient_balance": True}, {"stopped_after_requested_stage": True},
            {"reload_error": "unavailable"},
        ):
            failed = {**state["events"][-1], **change}
            history = {**state, "events": state["events"][:-1] + [failed]}
            with self.subTest(change=change):
                self.assertEqual(
                    list(design.stage_numbers(history, enabled=True, novel_plan_retry=retry)), []
                )
        self.assertEqual(list(design.stage_numbers(
            {**state, "stage_attempts": 5}, enabled=True, novel_plan_retry=retry,
        )), [])


class NovelPlanRetryTests(unittest.TestCase):
    def _fixture(self):
        candidates = [{"main_plot": [{"title": f"rejected {index}"}]} for index in (1, 2)]
        failures = []
        evidence_history = [
            {"stage": "story_bible", "attempt": 1, "status": "error"},
            {"stage": "story_bible", "attempt": 2, "status": "pending_novel_plan"},
        ]
        run_events = [SimpleNamespace(
            event_type="blueprint_stage_completed", payload={"stage": "story_bible"},
        )]
        for attempt, candidate in enumerate(candidates, 3):
            error = f"plan candidate rejected {attempt}"
            payload = {
                "stage": "novel_plan", "error": error,
                "error_type": "BlueprintCandidateValidationError",
                "rejected_candidate": candidate,
                "rejected_candidate_sha256": auto.digest(candidate),
            }
            run_events.extend((
                SimpleNamespace(event_type="blueprint_stage_started", payload={"stage": "novel_plan"}),
                SimpleNamespace(event_type="blueprint_stage_failed", payload=payload),
            ))
            failures.append({"stage": "novel_plan", "attempt": attempt, "status": "error",
                             "error": error, "reloaded_revision": attempt * 2 + 1,
                             "reloaded_status": "pending_novel_plan"})
        evidence = {"run_id": "run-1", "events": evidence_history + failures}
        evidence["stage_attempts"] = 4
        run = SimpleNamespace(
            run_id="run-1", status="pending_novel_plan", is_stale=False,
            authoritative_persisted=False, novel_plan_result=None,
            story_bible_result=object(), error=failures[-1]["error"], revision=9,
            events=run_events,
        )
        return evidence, run

    def test_retry_requires_two_current_run_candidate_rejections(self):
        evidence, run = self._fixture()
        self.assertTrue(auto.can_retry_novel_plan(evidence, run))
        self.assertEqual(list(design.stage_numbers(
            evidence, enabled=True,
            novel_plan_retry=lambda: auto.can_retry_novel_plan(evidence, run),
        )), [5])

        mutations = (
            {"status": "ready"}, {"is_stale": True}, {"authoritative_persisted": True},
            {"novel_plan_result": object()}, {"story_bible_result": None},
            {"run_id": "other"}, {"revision": 8}, {"error": "different"},
        )
        for change in mutations:
            with self.subTest(change=change):
                self.assertFalse(auto.can_retry_novel_plan(evidence, SimpleNamespace(**{
                    **vars(run), **change,
                })))

        changed_evidence = copy.deepcopy(evidence)
        changed_evidence["events"][-1]["reloaded_revision"] = run.revision - 1
        self.assertFalse(auto.can_retry_novel_plan(changed_evidence, run))
        changed_events = copy.deepcopy(run.events)
        changed_events[-1].payload["rejected_candidate_sha256"] = "0" * 64
        self.assertFalse(auto.can_retry_novel_plan(evidence, SimpleNamespace(**{
            **vars(run), "events": changed_events,
        })))
        wrong_error_type = copy.deepcopy(run.events)
        wrong_error_type[-1].payload["error_type"] = "TimeoutError"
        self.assertFalse(auto.can_retry_novel_plan(evidence, SimpleNamespace(**{
            **vars(run), "events": wrong_error_type,
        })))
        missing_candidate = copy.deepcopy(run.events)
        missing_candidate[-1].payload["rejected_candidate"] = None
        self.assertFalse(auto.can_retry_novel_plan(evidence, SimpleNamespace(**{
            **vars(run), "events": missing_candidate,
        })))


class AutoBookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.parent = self.base / "r8_test"
        self.root = self.parent / "r8_book"
        self.root.mkdir(parents=True)
        self.model = "deepseek-flash"
        self.db = "blueprint_runs_20261214T101010.db"
        self.expiry = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        self.brief = {"premise": "两位老朋友久别重逢。", "target_word_count": 8000}
        self.file = self.base / "source.json"
        self.file.write_text(json.dumps(self.brief), encoding="utf-8")
        self.scope = {
            "schema_version": 1, "profile": "custom", "planning_id": "plan-1", "edition_id": "book-1",
            "expires_at": self.expiry, "model": self.model,
            "blueprint_db_name": self.db, "workspace": str(self.root),
            "brief": {**self.brief, "expected_project_revision": 1},
            "input_sha256": auto.digest(self.file.read_bytes()), "policy": "all_chapters_grounded_v1",
        }
        env = patch.dict(os.environ, {
            "DEEPSEEK_MODEL": self.model, "DEEPSEEK_API_KEY": "offline",
            "NOVELFORGE_BLUEPRINT_DB_PATH": str(self.root / self.db),
            "R8_BLUEPRINT_REQUIREMENT_REVIEW_SHA256": "not-authorized",
            "R8_BRIEF_TO_EDITION_RECOVERY_CONFIRMED": "true",
        })
        env.start()
        self.addCleanup(env.stop)
        self.source = self.root / "blueprint.json"
        self.output = self.root / "edition.json"
        self.write(self.root / "authorization.json", self.scope)
        self.evidence = {
            "profile": "custom", "autobook_contract_sha256": auto.digest(self.scope),
            "novel_id": "fbc67311-45c7-4146-b75a-884ae3f178a4", "user_id": "test-owner",
            "run_id": "729b058b-e9bf-4666-ac26-a15c6ff89879", "blueprint_db_name": self.db,
            "model_configuration": {"provider": "deepseek", "requested_model": self.model},
            "events": [], "arc_batches": [], "chapter_batches": [],
            "source_brief_sha256": auto.digest(self.brief),
            "validation": {"acceptance_allowed": True, "requires_unresolved_confirmation": False,
                           "candidate_revision": 2, "compilation_revision": 1,
                           "expected_chapter_count": 2, "expected_arc_count": 1},
        }
        self.excerpts = ["他把手里的蓝伞递了过去", "她将伞靠在了窗台的左边"]
        self.payload = {
            "run_id": self.evidence["run_id"], "novel_id": self.evidence["novel_id"],
            "book_brief": self.brief, "candidate_revision": 2, "compilation_revision": 1,
            "arc_candidates": [{}], "coverage_report": {
                "requirements": [], "conflict_count": 0, "unresolved_count": 0, "covered_count": 0,
            },
            "chapter_candidates": [
                {"chapter_number": i, "candidate": {"summary": excerpt}}
                for i, excerpt in enumerate(self.excerpts, 1)
            ],
        }
        self.review = {
            "overall_status": "pass", "summary": "前因与后果可核实。", "findings": [],
            "unresolved_requirements": [], "chapter_checks": [
                {"chapter_number": i, "excerpt": excerpt, "reason": "雨伞归属和人物动机清晰。"}
                for i, excerpt in enumerate(self.excerpts, 1)
            ],
        }
        self.args = Namespace(
            workspace=self.parent, profile="custom", planning_id="plan-1", edition_id="book-1",
            brief_file=self.file, expires_at=self.expiry, authorize_planning=True,
            authorize_edition=True, resume=False, preflight_only=True,
        )

    def write(self, path, value):
        save_edition_evidence(path, dict(value), create_only=True)

    def record(self):
        raw = json.dumps(self.review)
        return {
            "planning_id": self.scope["planning_id"], "input_payload": self.payload,
            "input_sha256": auto.digest(self.payload), "run_revision": 12,
            "system_prompt_sha256": auto.digest((
                audit._system_prompt_for_profile("custom") + audit.ACCEPTANCE_EVIDENCE_PROMPT
            ).encode()),
            "model_call": {"provider": "deepseek", "model": self.model, "request_model": self.model,
                           "raw_content": raw, "raw_content_sha256": auto.digest(raw.encode())},
        }

    def accepted(self):
        return {**self.evidence, "planning_review": self.record(), "finished_at": "2026-12-01",
                "full_book_acceptance": {"status": "accepted", "revision": 17,
                                         "accepted_chapter_plan_count": 2, "accepted_story_arc_count": 1,
                                         "authoritative_persisted": True, "full_book_acceptance_complete": True}}

    def storage(self):
        for name in ("novels.db", "workflow_runs.db", "memory.db", "external_knowledge.db",
                     "temporal_graph.db", self.db):
            (self.root / name).touch()
        (self.root / "vector_db").mkdir()

    def checkpoint(self):
        return {
            "schema_version": 2, "run_binding": {}, "run_binding_sha256": auto.digest({}),
            "idempotency_key": "r8-auto-" + auto.digest(self.scope), "chapter_runs": [],
            "accepted_chapters": [], "events": [], "exports": {}, "checkpoint_status": "running",
            "blueprint_source": {"evidence_sha256": auto.digest(self.source.read_bytes())},
        }

    def test_custom_contract_has_no_fixed_story_assumptions(self):
        self.assertIn("第N章：", build_arc_instruction("custom"))
        self.assertNotIn("第N章：", build_arc_instruction("realism"))
        for value in (build_blueprint_instruction("custom"), build_arc_instruction("custom"),
                      build_chapter_plan_instruction("custom"), build_edition_instruction("custom", ""),
                      audit._system_prompt_for_profile("custom")):
            for token in ("铜铃", "星纹", "龙印", "阿岚", "潮峰", "REQ-019", "治疗费"):
                self.assertNotIn(token, value)
        for invalid in ({}, {"premise": " ", "target_word_count": 80000},
                        {**self.brief, "authoritative_persisted": True}, {**self.brief, "expected_project_revision": 3}):
            with self.assertRaises(ValueError):
                parse_author_brief(json.dumps(invalid).encode())

    def test_preflight_and_authorization_rejections_are_side_effect_free(self):
        with patch.object(auto.subprocess, "run") as child:
            self.assertEqual(auto.execute(self.args, self.base)["model_requests"], 0)
            for change in ({"authorize_planning": False}, {"authorize_edition": False},
                           {"planning_id": "book-1"}, {"expires_at": "2000-01-01T00:00:00Z"},
                           {"expires_at": "2099-01-01T00:00:00Z"}, {"workspace": self.base}):
                with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                    auto.execute(Namespace(**{**vars(self.args), **change}), self.base)
            with patch.dict(os.environ, DEEPSEEK_MODEL="invalid-model"), self.assertRaises(RuntimeError):
                auto.execute(self.args, self.base)
            child.assert_not_called()

    def test_findings_uncertainty_wrong_chapter_and_empty_pass_are_rejected(self):
        original = copy.deepcopy(self.review)
        for change in ({"overall_status": "review_required"}, {"overall_status": "fail"},
                       {"summary": " "}, {"findings": [{"severity": "minor"}]},
                       {"unresolved_requirements": ["REQ-001"]}, {"chapter_checks": []},
                       {"chapter_checks": list(reversed(original["chapter_checks"]))},
                       {"chapter_checks": [{**c, "excerpt": "这是不存在的虚构引文"} for c in original["chapter_checks"]]}):
            self.review = {**original, **change}
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                auto.verify_review(self.record(), self.scope, self.evidence)

    def test_pass_cannot_override_a_future_spoken_beat_in_an_arc_closing(self):
        line = "船是撑回来了，掌舵的人却换了"
        self.payload["novel_plan_candidate"] = {"main_plot": [
            dict(beat_id="tell", character_ids=["沈雾", "秦川"], title=line, target_chapter=2,
                 summary="傍晚沈雾对秦川说船是撑回来了、掌舵的人却换了。"),
        ]}
        arc = {"target_chapter_end": 1, "closing_state": f"秦川听沈雾点出“{line}”。"}
        self.payload["arc_candidates"] = [dict(candidate=arc)]
        with self.assertRaisesRegex(RuntimeError, "Premature Arc dialogue"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        beat = self.payload["novel_plan_candidate"]["main_plot"][0]
        beat.update(title="渡口相告", summary=f"次日沈雾对秦川说：“{line}”。")
        with self.assertRaisesRegex(RuntimeError, "Premature Arc dialogue"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        beat.update(summary=f"次日沈雾对秦川说：“{line}，且行装也不一样”。")
        auto.verify_review(self.record(), self.scope, self.evidence)
        beat.update(summary=f"次日秦川对沈雾说：“{line}”。")
        auto.verify_review(self.record(), self.scope, self.evidence)
        beat.update(summary=f"次日沈雾对秦川说：“{line}”。")
        self.payload["novel_plan_candidate"]["main_plot"].append(
            dict(beat_id="earlier", title="回船", summary=f"秦川听沈雾说“{line}”。", target_chapter=1))
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_review_rejects_a_future_beat_followed_by_an_extra_action(self):
        title = "码头各有各的规矩"
        summary = "沈雾向船主与掌柜询问旧船的去向，两人都含糊带过"
        beat = dict(beat_id="ask", title=title, target_chapter=8, summary=summary + "。")
        self.payload["novel_plan_candidate"] = {"main_plot": [beat]}
        turn = dict(title=f"第7章：{title}", description=summary + "；船主收好旧票。")
        arc = {"target_chapter_end": 7, "turning_points": [turn]}
        self.payload["arc_candidates"] = [dict(candidate=arc)]
        with self.assertRaisesRegex(RuntimeError, "Premature Arc.*第8章"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        for change in ({"target_chapter": 7}, {"title": "旧船下落"}, {"summary": summary + "才转身。"}):
            self.payload["novel_plan_candidate"]["main_plot"] = [{**beat, **change}]
            auto.verify_review(self.record(), self.scope, self.evidence)
        self.payload["novel_plan_candidate"]["main_plot"] = [beat, dict(beat, beat_id="distinct", target_chapter=7)]
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_review_cannot_pass_a_future_named_line_delivered_in_a_scene(self):
        line = "天色已经很晚，守桥的人也早就走了"
        self.payload["novel_plan_candidate"] = {"main_plot": [
            {"title": "过桥", "summary": f"林风告诉青云，{line}。", "target_chapter": 2},
        ]}
        first = self.payload["chapter_candidates"][0]["candidate"]
        first.update(chapter_number=1, scene_beats=[
            {"character_ids": ["林风", "青云"], "summary": f"林风说“{line}”。"}
        ])
        with self.assertRaisesRegex(RuntimeError, "Premature plot dialogue at chapter 1"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        first["scene_beats"][0]["summary"] = "林风跑向桥边。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_pass_cannot_hide_two_storage_actions_without_intervening_access(self):
        scenes = [dict(summary="她把原件收进抽屉。"), dict(summary="她把原件单独放入抽屉。")]
        _, good = self.citation_fixture(14, scenes=scenes)
        with self.assertRaisesRegex(RuntimeError, "Repeated storage at chapter 1"):
            auto.verify_review(good, self.scope, self.evidence)
        scenes.insert(1, dict(summary="她拉开抽屉取出原件。"))
        self.review = json.loads(good["model_call"]["raw_content"])
        _, good = self.citation_fixture(14, scenes=scenes)
        auto.verify_review(good, self.scope, self.evidence)

    def test_pass_cannot_replace_an_unheard_line_with_a_memory(self):
        for number, item in enumerate(self.payload["chapter_candidates"], 1):
            item["candidate"].update(chapter_number=number, pov_character_name="林风")
        first, second = [item["candidate"] for item in self.payload["chapter_candidates"]]
        first["scene_beats"] = [{"summary": "她在门外说“窗台上的伞是我的”。林风并未听见。"}]
        second["scene_beats"] = [{"summary": "林风想起昨日她说的那句“窗台上的伞是我的”。"}]
        with self.assertRaisesRegex(RuntimeError, "Unheard dialogue recalled at chapter 2"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        first["scene_beats"][0]["summary"] = "她在门外说“窗台上的伞是我的”。林风听得清楚。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_tampered_response_wrong_source_or_model_cannot_authorize_edition(self):
        record = self.record()
        raw = '{"overall_status":"fail",' + record["model_call"]["raw_content"][1:]
        record["model_call"].update(raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            auto.verify_review(record, self.scope, self.evidence)
        for key, value in (("model", "different"), ("provider", "other"),
                           ("request_model", "different"), ("raw_content", "{}")):
            record = self.record()
            record["model_call"][key] = value
            with self.assertRaises(RuntimeError):
                auto.verify_review(record, self.scope, self.evidence)
        self.payload["book_brief"] = {"premise": "另一部书"}
        with self.assertRaises(RuntimeError):
            auto.verify_review(self.record(), self.scope, self.evidence)

    def test_planning_prompt_cannot_be_replaced_by_a_prior_version(self):
        scope = {**self.scope, "policy": "all_chapters_grounded_v2"}
        record = self.record()
        with self.assertRaisesRegex(RuntimeError, "not bound"):
            auto.verify_review(record, scope, self.evidence)
        record["system_prompt_sha256"] = auto.review_prompt_hash(scope)
        auto.verify_review(record, scope, self.evidence)
        with self.assertRaisesRegex(RuntimeError, "Unknown"):
            auto.review_prompt_hash({**scope, "policy": "other"})

    def test_legacy_fixed_profile_prompt_hashes_remain_replayable(self):
        from scripts.audit_blueprint_plan_deepseek import planning_review_prompt

        scope = {**self.scope, "profile": "realism", "policy": "all_chapters_grounded_v2"}
        record = self.record()
        record["input_payload"]["book_brief"] = {
            key: value for key, value in scope["brief"].items() if key != "expected_project_revision"
        }
        record["input_sha256"] = auto.digest(record["input_payload"])
        legacy_prompt = planning_review_prompt(
            "realism", require_chapter_checks=True, continuity_review=True, report_repair_scope=False,
            check_source_attribution=False, check_arc_alignment=False, structured_findings=False,
            finding_schema_version=1, include_mystery_fixture_ruling=True,
        )
        record["system_prompt_sha256"] = auto.digest(legacy_prompt.encode())
        self.assertIn(record["system_prompt_sha256"], auto.accepted_review_prompt_hashes(scope))
        auto.check_review_source(record, scope, self.evidence)

        current_scope = {
            **scope, "policy": auto.repair.POLICY, "structured_findings": True,
            "check_source_attribution": True, "check_arc_alignment": True,
            "finding_schema_version": auto.CURRENT_FINDING_SCHEMA_VERSION,
        }
        current_legacy = planning_review_prompt(
            "realism", require_chapter_checks=True, continuity_review=True, report_repair_scope=True,
            check_source_attribution=True, check_arc_alignment=True, structured_findings=True,
            finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            include_mystery_fixture_ruling=True,
        )
        current_record = copy.deepcopy(record)
        current_record["system_prompt_sha256"] = auto.digest(current_legacy.encode())
        current_record["model_call"].update(
            user_prompt_sha256=auto.digest(audit.indexed_review_message(
                current_record["input_payload"], finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            ).encode()),
            reasoning_effort="none", response_format="json_object", max_tokens=32000,
        )
        self.assertIn(
            current_record["system_prompt_sha256"], auto.accepted_review_prompt_hashes(current_scope),
        )
        auto.check_review_source(current_record, current_scope, self.evidence)

    def test_custom_finding_example_matches_repair_contract_and_cannot_replace_an_old_prompt(self):
        self.repair_fixture()
        self.scope.update(check_source_attribution=True, check_arc_alignment=True)
        record = self.record()
        record["model_call"]["finish_reason"] = "stop"
        old = (audit._system_prompt_for_profile("custom") + audit.CONTINUITY_REVIEW_PROMPT
               + audit.REPAIR_SCOPE_PROMPT + audit.SOURCE_CHECK_PROMPT + audit.ARC_ALIGNMENT_PROMPT
               + audit.ACCEPTANCE_EVIDENCE_PROMPT)
        record["system_prompt_sha256"] = auto.digest(old.encode())
        self.assertEqual(auto.checked_review(record, self.scope, self.evidence), self.review)
        self.scope["structured_findings"] = True
        with self.assertRaisesRegex(RuntimeError, "not bound"):
            auto.checked_review(record, self.scope, self.evidence)
        prompt = audit.planning_review_prompt(
            "custom", require_chapter_checks=True, continuity_review=True, report_repair_scope=True,
            check_source_attribution=True, check_arc_alignment=True, structured_findings=True,
        )
        self.assertEqual(auto.digest(prompt.encode()), auto.review_prompt_hash(self.scope))
        example, = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"overall_status"')]
        self.assertEqual(example["findings"][0]["repair_chapters"], [2])
        self.assertIn("upstream_consistent", example)
        self.assertIn("continuity_dependencies[0]", prompt)
        self.assertIn(audit.ARC_ALIGNMENT_PROMPT, prompt)
        self.assertIn(audit.ACCEPTANCE_EVIDENCE_PROMPT, prompt)
        del self.review["findings"][0]["repair_chapters"]
        with self.assertRaisesRegex(RuntimeError, "missing"):
            auto.repair.request_data(self.payload, self.review, locate=True)

    def test_non_mystery_reviews_do_not_inherit_the_mystery_fixture_ruling(self):
        for profile in ("custom", "realism", "fantasy"):
            with self.subTest(profile=profile):
                prompt = audit._system_prompt_for_profile(profile)
                self.assertNotIn("REQ-019", prompt)
                self.assertNotIn("潮峰", prompt)
                self.assertNotIn("原定关闭时点", prompt)
        self.assertIn("REQ-019", audit._system_prompt_for_profile("mystery"))

    def test_realism_repair_is_limited_to_the_new_structured_review_contract(self):
        old = {**self.scope, "profile": "realism", "policy": "all_chapters_grounded_v2"}
        self.assertFalse(auto.repair.supports_automatic_review(old))

        current = {
            **old, "policy": auto.repair.POLICY, "structured_findings": True,
            "check_source_attribution": True, "check_arc_alignment": True,
            "finding_schema_version": auto.CURRENT_FINDING_SCHEMA_VERSION,
        }
        self.assertTrue(auto.repair.supports_automatic_review(current))
        for change in (
            {"structured_findings": False}, {"check_source_attribution": False},
            {"check_arc_alignment": False}, {"finding_schema_version": 8},
            {"profile": "mystery"}, {"policy": "all_chapters_grounded_v2"},
        ):
            with self.subTest(change=change):
                self.assertFalse(auto.repair.supports_automatic_review({**current, **change}))

        prompt = audit.planning_review_prompt(
            "realism", require_chapter_checks=True, continuity_review=True, report_repair_scope=True,
            check_source_attribution=True, check_arc_alignment=True, structured_findings=True,
            finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
        )
        self.assertIn("chapter_actions", prompt)
        self.assertIn("逐项核对文件、录音", prompt)
        with self.assertRaisesRegex(ValueError, "local-repair"):
            audit.planning_review_prompt(
                "mystery", require_chapter_checks=True, continuity_review=True, report_repair_scope=True,
                check_source_attribution=True, check_arc_alignment=True, structured_findings=True,
                finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            )

    def test_realism_autobook_scope_enables_bounded_repair_without_model_preflight_calls(self):
        args = Namespace(**{
            **vars(self.args), "profile": "realism", "brief_file": None,
        })
        captured = []
        with patch.object(auto, "check_scope", side_effect=lambda scope: captured.append(copy.deepcopy(scope))):
            result = auto.execute(args, self.base)
        self.assertEqual(result["status"], "preflight_passed")
        self.assertEqual(result["model_requests"], 0)
        scope, = captured
        self.assertEqual(scope["policy"], auto.repair.POLICY)
        self.assertTrue(scope["structured_findings"])
        self.assertTrue(scope["check_source_attribution"])
        self.assertTrue(scope["check_arc_alignment"])
        self.assertTrue(scope["locate_chapter_quotes"])
        self.assertEqual(scope["finding_schema_version"], auto.CURRENT_FINDING_SCHEMA_VERSION)

    def test_machine_pass_cannot_hide_conflicting_advance_sources(self):
        self.payload["story_bible_candidate"] = {"characters": [
            {"canonical_name": "周小南"}, {"canonical_name": "罗芳"},
        ]}
        candidate = self.payload["chapter_candidates"][0]["candidate"]
        candidate["continuity_dependencies"] = ["车票钱出自罗芳积蓄。药费出自周小南存款。"]
        candidate["scene_beats"] = [{"summary": "他把钱交给罗芳，说是还她垫的车票和药费。"}]
        with self.assertRaisesRegex(RuntimeError, "Conflicting payment records at chapter 1"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        candidate["scene_beats"][0]["summary"] = "他把钱交给罗芳，说是还她垫的车票。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_model_pass_does_not_spend_a_labelled_future_arc_turn(self):
        action = "她拿着信件走到码头，船夫当场拒绝让她上船，约好明日这个时辰再来。"
        self.payload["arc_candidates"][0]["candidate"] = dict(
            target_chapter_start=1, target_chapter_end=2,
            turning_points=[dict(title="第2章：船夫拒绝", description=action)],
        )
        first, second = [c["candidate"] for c in self.payload["chapter_candidates"]]
        first.update(chapter_number=1, scene_beats=[dict(summary=action)])
        with self.assertRaisesRegex(RuntimeError, "Premature Arc action at chapter 1"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        second.update(chapter_number=2, scene_beats=[dict(summary=action)])
        first["scene_beats"][0]["summary"] = "她接到一封信。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_model_pass_does_not_repeat_a_first_disclosure(self):
        first, second = [c["candidate"] for c in self.payload["chapter_candidates"]]
        first.update(chapter_number=1, closing_state="徐风在候车室第一次听说最后一班列车已经取消。")
        second.update(chapter_number=2, scene_beats=[
            {"character_ids": ["徐风"], "summary": "徐风在旁听清，第一次知道最后一班列车已经取消。"},
        ])
        with self.assertRaisesRegex(RuntimeError, "Repeated first disclosure at chapter 2"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        second["scene_beats"][0]["summary"] = "徐风在旁听清，第一次知道最后一班列车取消的缘由。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_model_pass_does_not_roll_a_deadline_forward_overnight(self):
        candidate = self.payload["chapter_candidates"][0]["candidate"]
        candidate.update(closing_state="阿平明早来取行李。", continuity_dependencies=["期限为明早来取行李。"],
                         scene_beats=[{"summary": "当夜，阿平明早来取行李。"},
                                      {"summary": "次日清早，阿平明早来取行李。"}])
        with self.assertRaisesRegex(RuntimeError, "Chapter deadline conflict at 1"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        candidate["scene_beats"][1]["summary"] = "次日清晨另约，阿平明早来取行李。"
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_pass_requires_evidence_for_each_arc_when_authorized(self):
        self.scope.update(policy=auto.repair.POLICY, check_source_attribution=True, check_arc_alignment=True)
        self.review.update(upstream_consistent=True)
        for item in self.payload["chapter_candidates"]:
            item.update(candidate_revision=1, revision_origin="generated")
        self.evidence["validation"]["expected_arc_count"] = 2
        self.payload["arc_candidates"] = [
            {"path": f"arcs.v1.a{i}", "volume_number": 1, "arc_number": i, "candidate": {"closing_state": text}}
            for i, text in enumerate([self.excerpts[0], "她已归还。"], 1)
        ]
        checks = [
            {"path": arc["path"], "closing_excerpt": arc["candidate"]["closing_state"], "reason": "持有人一致"}
            for arc in self.payload["arc_candidates"]
        ]
        def record(rows):
            self.review["arc_checks"] = rows
            data = self.record()
            data["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
            data["model_call"]["finish_reason"] = "stop"
            return data
        auto.verify_review(record(checks), self.scope, self.evidence)
        legacy = dict(self.scope)
        legacy.pop("check_arc_alignment")
        self.assertNotEqual(auto.review_prompt_hash(legacy), auto.review_prompt_hash(self.scope))
        for rows in [None, checks[:1], checks[::-1], [None, checks[1]],
                     [checks[0], {**checks[1], "closing_excerpt": "她已归还"}],
                     [{**checks[0], "reason": " "}, checks[1]],
                     [{**checks[0], "closing_excerpt": self.excerpts[1]}, checks[1]]]:
            with self.subTest(rows=rows), self.assertRaisesRegex(RuntimeError, "Arc"):
                auto.verify_review(record(rows), self.scope, self.evidence)

    def repair_fixture(self, *, misplaced_quote=False):
        self.scope["policy"] = auto.repair.POLICY
        for item in self.payload["chapter_candidates"]:
            item.update(candidate_revision=1, revision_origin="generated")
            item["candidate"].update(arc_id="arc", chapter_number=item["chapter_number"], title="雨伞")
        path = "chapters.1.candidate.summary"
        self.review.update(upstream_consistent=True)
        final = copy.deepcopy(self.review)
        self.review.update(
            overall_status="review_required", chapter_checks=[], findings=[{
                "severity": "major", "analysis": "需要说明伞的原持有人", "repair_chapters": [1],
                "evidence": [{"path": path, "excerpt": self.excerpts[0]}],
            }],
        )
        if misplaced_quote:
            self.scope["locate_chapter_quotes"] = True
            self.review["findings"][0]["evidence"][0]["path"] = "chapters.1.candidate.title"
        record = self.record()
        record["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        record["model_call"]["finish_reason"] = "stop"
        data = auto.repair.request_data(self.payload, self.review, locate=misplaced_quote)
        change = {"path": path, "value": "她向他借伞，" + self.excerpts[0]}
        raw = json.dumps({"status": "revised", "reason": "补充借伞缘由", "changes": [change]})
        call = {
            "provider": "deepseek", "model": self.model, "request_model": self.model, "finish_reason": "stop",
            "raw_content": raw, "raw_content_sha256": auto.digest(raw.encode()),
            "input_sha256": auto.digest(data), "system_prompt_sha256": auto.digest(auto.repair.SYSTEM.encode()),
        }
        return data, call, record, final

    def test_only_exact_empty_dependency_leaves_can_require_structural_repairs(self):
        _, call, _, _ = self.repair_fixture()
        candidate = self.payload["chapter_candidates"][0]["candidate"]
        candidate["continuity_dependencies"] = ["保留原有约定", "", ""]
        base = "chapters.1.candidate.continuity_dependencies"
        paths = [base + "[1]", base + "[2]"]
        finding = dict(severity="minor", analysis="末两项空缺", repair_chapters=[1],
                       evidence=[dict(path=p, excerpt="") for p in paths])
        self.review["findings"].append(finding)
        data = auto.repair.request_data(self.payload, self.review, locate=True)
        self.assertEqual(data["required_dependency_fills"], paths)
        self.assertEqual(data["audit"], self.review)
        call["input_sha256"] = auto.digest(data)
        with self.assertRaisesRegex(RuntimeError, "Missing required continuity"):
            auto.repair.replay(data, call, self.model)
        reply = json.loads(call["raw_content"])
        reply["changes"].extend([dict(path=paths[0], value="前章借伞未还"), dict(path=paths[1], value="本章还伞")])
        call.update(raw_content=json.dumps(reply), raw_content_sha256=auto.digest(json.dumps(reply).encode()))
        _, changed = auto.repair.replay(data, call, self.model)
        self.assertEqual(changed[0].continuity_dependencies, ["保留原有约定", "前章借伞未还", "本章还伞"])
        limited = auto.repair.request_data(self.payload, dict(self.review, findings=[finding]))
        self.assertEqual(limited["dependency_fills_only"], [1])
        call["input_sha256"] = auto.digest(limited)
        with self.assertRaisesRegex(RuntimeError, "cannot authorize other fields"):
            auto.repair.replay(limited, call, self.model)
        reply["changes"].pop(0)
        call.update(raw_content=json.dumps(reply), raw_content_sha256=auto.digest(json.dumps(reply).encode()))
        auto.repair.replay(limited, call, self.model)
        reply["changes"][1]["value"] = "前章 借伞未还"
        call.update(raw_content=json.dumps(reply), raw_content_sha256=auto.digest(json.dumps(reply).encode()))
        with self.assertRaisesRegex(RuntimeError, "duplicate continuity"):
            auto.repair.replay(limited, call, self.model)
        for invalid in (dict(severity="major"), dict(repair_chapters=[2]), dict(evidence=[]),
                        *[dict(evidence=[dict(path=p, excerpt="")]) for p in
                          (base + "[0]", base + "[3]", "chapters.1.candidate.summary", "book_brief.language")]):
            bad = dict(self.review, findings=[{**finding, **invalid}])
            with self.subTest(change=invalid), self.assertRaisesRegex(RuntimeError, "exact source"):
                auto.repair.request_data(self.payload, bad, locate=True)

    def test_relocate_unique_chapter_quote_preserves_original_and_all_repair_limits(self):
        self.repair_fixture()
        ref = self.review["findings"][0]["evidence"][0]
        ref["path"] = "chapters.1.candidate.title"
        original = copy.deepcopy(self.review)
        with self.assertRaisesRegex(RuntimeError, "exact source"):
            auto.repair.request_data(self.payload, self.review)
        data = auto.repair.request_data(self.payload, self.review, locate=True)
        self.assertEqual(self.review, original)
        self.assertEqual(data["audit"]["findings"][0]["evidence"][0], {
            "path": "chapters.1.candidate.summary", "excerpt": ref["excerpt"],
        })
        self.assertEqual(data["allowed_chapters"], [1])
        correction, = data["quote_path_corrections"]
        self.assertEqual(correction["old_path"], ref["path"])
        self.assertEqual(correction["new_path"], "chapters.1.candidate.summary")
        self.assertEqual(correction["excerpt_sha256"], auto.digest(ref["excerpt"].encode()))
        for changes in [
            {"path": "chapters.2.candidate.title"}, {"path": "chapters.1.candidate.unknown"},
            {"path": "book_brief.premise"}, {"path": None},
            {"excerpt": ref["excerpt"][:7]}, {"excerpt": "完全找不到这段原文"},
        ]:
            review = copy.deepcopy(original)
            review["findings"][0]["evidence"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(RuntimeError, "exact source"):
                auto.repair.request_data(self.payload, review, locate=True)
        for field, value in (("reveal", ref["excerpt"]), ("summary", ref["excerpt"] * 2)):
            payload = copy.deepcopy(self.payload)
            payload["chapter_candidates"][0]["candidate"][field] = value
            with self.assertRaisesRegex(RuntimeError, "exact source"):
                auto.repair.request_data(payload, original, locate=True)
        self.review["findings"][0]["severity"] = "blocking"
        with self.assertRaisesRegex(RuntimeError, "blocked"):
            auto.repair.request_data(self.payload, self.review, locate=True)

    def test_repair_scope_is_chapter_local_and_requires_exact_evidence(self):
        data, call, _, _ = self.repair_fixture()
        for change in ({"upstream_consistent": False}, {"overall_status": "fail"},
                       {"unresolved_requirements": ["待定"]}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                auto.repair.request_data(self.payload, {**self.review, **change})
        for change in ({"severity": "blocking"}, {"repair_chapters": [True]}, {"repair_chapters": [2]},
                       {"repair_chapters": []}, {"evidence": [{"path": "compilation.x", "excerpt": "雨伞"}]},
                       {"evidence": [{"path": "chapters.1.candidate.summary", "excerpt": "错误引文"}]}):
            finding = {**self.review["findings"][0], **change}
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                auto.repair.request_data(self.payload, {**self.review, "findings": [finding]})
        for path in ("chapters.2.candidate.summary", "chapters.1.candidate.target_word_count",
                     "chapters.1.candidate.metadata", "chapters.1.candidate.scene_beats[0].character_ids",
                     "chapters.1.candidate.arc_id", "chapters.1.candidate.chapter_number"):
            raw = json.loads(call["raw_content"])
            raw["changes"][0]["path"] = path
            value = json.dumps(raw)
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                auto.repair.replay(data, dict(call, raw_content=value,
                                            raw_content_sha256=auto.digest(value.encode())), self.model)

    def test_upstream_citation_can_only_support_a_directly_cited_chapter(self):
        self.repair_fixture()
        self.payload["story_bible_candidate"] = {"rules": ["只允许雨中借伞"]}
        finding = self.review["findings"][0]
        rule = {"path": "story_bible_candidate.rules[0]", "excerpt": "只允许雨中借伞"}
        finding["evidence"].append(rule)
        self.assertEqual(auto.repair.eligible(self.payload, self.review), [1])
        rule["excerpt"] = "晴天可以借伞"
        with self.assertRaisesRegex(RuntimeError, "exact source"):
            auto.repair.eligible(self.payload, self.review)
        rule["excerpt"] = "只允许雨中借伞"
        finding["evidence"] = [rule]
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            auto.repair.eligible(self.payload, self.review)

    async def test_structured_edit_keeps_budget_for_complete_json_and_rejects_truncation(self):
        data, call, _, _ = self.repair_fixture()
        config = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                 deepseek_model=self.model, deepseek_api_key="test")
        payload = json.loads(call["raw_content"])
        payload["changes"] = {item["path"]: item["value"] for item in payload["changes"]}
        response = SimpleNamespace(provider="deepseek", model=self.model, finish_reason="stop",
                                   content=json.dumps(payload), usage=None)
        with patch("app.config.settings.get_settings", return_value=config), patch(
            "app.llm.bootstrap.llm_manager.chat", AsyncMock(return_value=response)
        ) as chat:
            record = await auto.repair.generate(data, self.model)
        request = chat.await_args.args[1]
        self.assertEqual((request.provider, request.reasoning_effort, request.response_format),
                         ("deepseek", "none", "json_object"))
        self.assertEqual(record["system_prompt_sha256"], auto.digest(request.messages[0].content.encode()))
        self.assertEqual(record["user_prompt_sha256"], auto.digest(request.messages[1].content.encode()))
        self.assertIn("chapters.2.candidate.summary", request.messages[1].content)
        self.assertEqual(record["edit_prompt_version"], 6)
        self.assertIn("路径作键", request.messages[0].content)
        self.assertNotIn("work_orders", request.messages[0].content)
        expected = auto.repair.replay(data, record, self.model)
        for v in (2, 3):
            legacy = dict(call, edit_prompt_version=v,
                          system_prompt_sha256=auto.digest(auto.repair.edit_prompt(v).encode()))
            if v == 3:
                legacy["user_prompt_sha256"] = record["user_prompt_sha256"]
            self.assertEqual(auto.repair.replay(data, legacy, self.model), expected)
        path = "chapters.1.candidate.summary"
        duplicate = response.content.replace(f'"{path}":', f'"{path}":"first","{path}":')
        for raw in (duplicate, call["raw_content"], response.content.replace(path, "chapters.2.candidate.summary"),
                    response.content.replace(path, "chapters.1.candidate.chapter_number")):
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                auto.repair.replay(data, dict(record, raw_content=raw, raw_content_sha256=auto.digest(raw.encode())),
                                   self.model)
        with self.assertRaisesRegex(RuntimeError, "Unverified"):
            auto.repair.replay(dict(data, all_groups=[[1], [2]]), record, self.model)
        for field, value in (("finish_reason", "length"), ("edit_prompt_version", 1),
                             ("user_prompt_sha256", "0" * 64),
                             ("edit_prompt_version", 99)):
            with self.subTest(field=field, value=value), self.assertRaises(RuntimeError):
                auto.repair.replay(data, {**record, field: value}, self.model)

    def test_echoed_fields_cannot_replace_a_required_substantive_chapter_change(self):
        data, call, _, _ = self.repair_fixture()
        result = json.loads(call["raw_content"])
        echo = {"path": "chapters.1.candidate.title", "value": " 雨伞 "}
        def replay(changes):
            raw = json.dumps({**result, "changes": changes})
            return auto.repair.replay(
                data, dict(call, raw_content=raw, raw_content_sha256=auto.digest(raw.encode())), self.model,
            )
        self.assertEqual(replay([echo, *result["changes"]]), replay(result["changes"]))
        with self.assertRaisesRegex(RuntimeError, "every indicated chapter"):
            replay([echo])
        with self.assertRaisesRegex(RuntimeError, "repeated"):
            replay([echo, echo, *result["changes"]])
        data["allowed_chapters"].append(2)
        call["input_sha256"] = auto.digest(data)
        with self.assertRaisesRegex(RuntimeError, "every indicated chapter"):
            replay([*result["changes"], {"path": "chapters.2.candidate.title", "value": "雨伞"}])

    def test_required_replacements_cannot_be_skipped_or_echoed_with_whitespace(self):
        data, call, _, _ = self.repair_fixture()
        path = "chapters.1.candidate.summary"
        data["required_replacements"] = {path: self.excerpts[0]}
        def replay(edit):
            value = json.loads(call["raw_content"])
            value["changes"] = [edit]
            raw = json.dumps(value)
            return auto.repair.replay(data, dict(call, input_sha256=auto.digest(data), raw_content=raw,
                                                raw_content_sha256=auto.digest(raw.encode())), self.model)
        with self.assertRaisesRegex(RuntimeError, "Missing required"):
            replay({"path": "chapters.1.candidate.title", "value": "雨伞归还"})
        with self.assertRaisesRegex(RuntimeError, "still present"):
            replay({"path": path, "value": " ".join(self.excerpts[0]) + "。"})
        expected, _ = replay({"path": path, "value": "他收好蓝伞。"})
        self.assertEqual(expected["chapter_candidates"][0]["candidate"]["summary"], "他收好蓝伞。")

    def test_second_finding_format_retains_legacy_hash_and_only_defines_repair_array_once(self):
        self.scope.update(policy=auto.repair.POLICY, structured_findings=True,
                          check_arc_alignment=True, check_source_attribution=True)
        old = auto.review_prompt_hash(self.scope)
        self.assertEqual(old, auto.review_prompt_hash(dict(self.scope, finding_schema_version=1)))
        self.scope["finding_schema_version"] = 2
        prompt = audit.planning_review_prompt(
            "custom", require_chapter_checks=True, continuity_review=True, report_repair_scope=True,
            check_source_attribution=True, check_arc_alignment=True, structured_findings=True,
            finding_schema_version=2,
        )
        self.assertNotEqual(auto.digest(prompt.encode()), old)
        self.assertEqual(auto.digest(prompt.encode()), auto.review_prompt_hash(self.scope))
        self.assertIn("每个 JSON 对象内的键只能出现一次", prompt)
        self.assertNotIn("每项 finding 增加 repair_chapters", prompt)
        for invalid in (True, auto.CURRENT_FINDING_SCHEMA_VERSION + 1, "2"):
            with self.assertRaises(ValueError):
                auto.review_prompt_hash(dict(self.scope, finding_schema_version=invalid))
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            json.loads('{"repair_chapters":[2],"repair_chapters":[2]}', object_pairs_hook=auto._unique_fields)

    async def test_custom_review_uses_actual_counts_and_requires_exact_per_chapter_evidence(self):
        self.scope.update(policy=auto.repair.POLICY, check_source_attribution=True, check_arc_alignment=True,
                          structured_findings=True, finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION)
        self.payload["arc_candidates"] = [
            {"path": "arcs.v1.a1", "volume_number": 1, "arc_number": 1,
             "candidate": {"closing_state": self.excerpts[1]}}
        ]
        for item in self.payload["chapter_candidates"]:
            item.update(candidate_revision=1, revision_origin="generated")
        self.review.update(upstream_consistent=True, findings={"upstream": [], "1": [], "2": []}, arc_checks=[
            {"path": "arcs.v1.a1", "closing_excerpt": self.excerpts[1], "reason": "归还了雨伞。"},
        ])
        record = self.record()
        record["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        config = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                 deepseek_model=self.model, deepseek_api_key="test")
        response = SimpleNamespace(provider="deepseek", model=self.model, finish_reason="stop",
                                   content=record["model_call"]["raw_content"], usage=None)
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, record["model_call"] = await audit._review(
                self.payload, profile="custom", max_tokens=32000, require_chapter_checks=True,
                continuity_review=True, report_repair_scope=True, check_source_attribution=True,
                structured_findings=True, check_arc_alignment=True,
                finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            )
        system, user = chat.await_args.args[1].messages
        self.assertNotIn("20 项 chapter_checks", system.content)
        self.assertIn("chapter_actions", system.content)
        self.assertIn("限知叙事逐场核实", system.content)
        self.assertIn("relationships、secret、initial_state", system.content)
        self.assertIn("分析和任务只列一次", system.content)
        self.assertIn("任何未解决的实质疑点都须保留", system.content)
        self.assertIn("同一根因只在一组报告一次", system.content)
        self.assertNotIn("findings 数组", system.content)
        self.assertIn('"findings":{"upstream":[],"1":[],"2":[]}', user.content)
        self.assertIn("先写根对象的 upstream_consistent", user.content)
        self.assertIn("第一次知道和后来确认", system.content)
        self.assertIn("明确没听见", system.content)
        self.assertIn("不要省去中间动作", user.content)
        self.assertIn("不引用 chapters.* 也能证明", user.content)
        self.assertIn("逐章引文索引", user.content)
        self.assertIn("不能用索引代替全章核查", system.content)
        self.assertIn("阶段与故事弧可以交叉", system.content)
        self.assertIn("midpoint_chapter", system.content)
        self.assertEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=15)),
                         "3c485622e59c62adbae7d36cb8ddc09a957b9424228eb34c87ff60ec70bef2ee")
        self.assertEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=13)),
                         "2e48bd69f45a66bb7e1eaca608e7944169abdf9bdbc1f241fb6a93a189e6f50b")
        self.assertEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=12)),
                         "34c96dc9eccc870d13037fc53deea70bc5c0a3da3638282508b7eef0dc91a0a4")
        self.assertEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=11)),
                         "7913a42b5dd7b67120bfd293284f12839b7373964481c98f867de2820d2ed739")
        self.assertTrue(audit.indexed_review_message(self.payload, finding_schema_version=11)
                        .endswith('["upstream","1","2"]'))
        self.assertEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=10)),
                         "f0728257660ad93e3613515abf4d0487b2fb8eec6f77a769f71e09fe6d535b28")
        previous = dict(self.scope, finding_schema_version=9)
        self.assertEqual(auto.review_prompt_hash(previous),
                         "ae884168f2fdaadffb3ff17b6c1990c996ed543d5655c711746778ee65f158f3")
        self.assertNotEqual(auto.review_prompt_hash(previous), record["system_prompt_sha256"])
        self.assertNotIn("repair_chapters", system.content)
        self.assertNotIn("recommended_action", system.content)
        self.assertNotEqual(auto.review_prompt_hash(dict(self.scope, finding_schema_version=8)),
                            record["system_prompt_sha256"])
        self.assertIn("本次全书共 2 章、1 弧", user.content)
        self.assertEqual(auto.digest(system.content.encode()), record["system_prompt_sha256"])
        auto.verify_review(record, self.scope, self.evidence)
        for changed in ({"max_tokens": 12000}, {"reasoning_effort": "medium"}, {"response_format": None}):
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, "provenance"):
                auto.verify_review(dict(record, model_call={**record["model_call"], **changed}),
                                   self.scope, self.evidence)
        legacy = audit.indexed_review_message(self.payload, finding_schema_version=7)
        self.assertNotEqual(legacy, user.content)
        old_hash = auto.digest(legacy.encode())
        with self.assertRaisesRegex(RuntimeError, "provenance"):
            auto.verify_review(dict(record, model_call=dict(record["model_call"], user_prompt_sha256=old_hash)),
                               self.scope, self.evidence)
        self.review["chapter_checks"].pop()
        shortened = json.dumps(self.review)
        record["model_call"].update(raw_content=shortened, raw_content_sha256=auto.digest(shortened.encode()))
        with self.assertRaisesRegex(RuntimeError, "every chapter"):
            auto.verify_review(record, self.scope, self.evidence)

    def test_chapter_quote_index_contains_only_verbatim_local_evidence(self):
        first, second = self.payload["chapter_candidates"]
        first["candidate"].update(
            reveal="她将旧票单独锁入了柜子", scene_beats=[{
                "title": "不属于可引用字段的标题",
                "summary": "雨夜散场次日清晨，他说“她还得再等上好几天才会来，咱们走吧”，蓝伞挂在老榆树上等她来取。",
            }],
        )
        second["candidate"].update(summary="太短", scene_beats=[{"purpose": self.excerpts[1]}])
        self.payload["novel_plan_candidate"] = {"summary": "这是一句仅来自总纲的文字"}
        original = copy.deepcopy(self.payload)
        index = audit._chapter_quote_index(self.payload)
        rows = json.loads(index.splitlines()[-1])
        self.assertEqual([row[0] for row in rows], [1, 2])
        self.assertIn(["scene_beats[0].summary", "蓝伞挂在老榆树上等她来取"], rows[0][1])
        self.assertEqual(rows[1][1], [["scene_beats[0].purpose", self.excerpts[1]]])
        for n, samples in rows:
            for _, quote in samples:
                self.assertTrue(auto.chapter_check_matches(n, self.payload["chapter_candidates"][n - 1],
                                                          dict(chapter_number=n, excerpt=quote, reason="核对交接")))
        for quote in (self.excerpts[1], first["candidate"]["reveal"], "不属于可引用字段的标题",
                      self.payload["novel_plan_candidate"]["summary"], "他把蓝伞递了过去然后转身"):
            self.assertFalse(auto.chapter_check_matches(1, first, dict(chapter_number=1, excerpt=quote, reason="误引")))
        previous = audit.indexed_review_message(self.payload, finding_schema_version=13)
        current = audit.indexed_review_message(self.payload, finding_schema_version=14)
        self.assertNotIn(index, previous)
        self.assertIn(index, current)
        self.assertIn(audit._canonical(audit.indexed_chapters(original)), current)
        self.assertEqual(original, self.payload)

    def test_chapter_quote_index_omits_whole_supplement_when_incomplete_or_too_large(self):
        chapters = self.payload["chapter_candidates"]
        chapters[1]["candidate"]["summary"] = "只有短语"
        self.assertEqual(audit._chapter_quote_index(self.payload), "")
        chapters[:] = [dict(chapter_number=n, candidate={"summary": "她没有把伞还给门外的老人。"}) for n in range(1, 301)]
        self.assertEqual(audit._chapter_quote_index(self.payload), "")
        self.assertIn("chapters.300.candidate.summary", audit.indexed_review_message(
            self.payload, finding_schema_version=14))

    def test_recurring_quote_index_uses_scene_coordinates_and_never_shortens_sources(self):
        line = "河边最后一班船开走了"
        first = self.payload["chapter_candidates"][0]["candidate"]
        second = self.payload["chapter_candidates"][1]["candidate"]
        first["scene_beats"] = [{"summary": "她说“只在这一章提到”，又说“只在这一章提到”。"},
                                {"summary": f"她说“{line}”，过了一会又说“{line}”。"}]
        second["scene_beats"] = [{"summary": f"他想起她说“{line}”。"}]
        before = copy.deepcopy(self.payload)
        index = audit._recurring_quote_index(self.payload)
        self.assertEqual(json.loads(index.splitlines()[-1]), [[line, [
            [1, 1, first["scene_beats"][1]["summary"]], [2, 0, second["scene_beats"][0]["summary"]],
        ]]])
        self.assertNotIn(index, audit.indexed_review_message(self.payload, finding_schema_version=12))
        self.assertIn(index, audit.indexed_review_message(self.payload, finding_schema_version=13))
        self.assertEqual(before, self.payload)
        for c in (first, second):
            c["scene_beats"] = [{"summary": f"“{line}{i}”"} for i in range(160)]
        self.assertEqual(audit._recurring_quote_index(self.payload), "")
        message = audit.indexed_review_message(self.payload, finding_schema_version=13)
        self.assertIn(f"“{line}159”", message)
        self.assertIn("chapters.2.candidate.scene_beats[159].summary", message)

    def test_grouped_review_checks_frozen_order_coverage_duplicates_and_actions(self):
        from scripts.r8_autobook_status import _review_progress

        self.repair_fixture()
        self.scope.update(structured_findings=True, check_arc_alignment=True,
                          check_source_attribution=True, finding_schema_version=11)
        refs = [{"path": f"chapters.{n}.candidate.summary", "excerpt": excerpt}
                for n, excerpt in enumerate(self.excerpts, 1)]
        finding = dict(severity="major", evidence=refs, analysis="仍需补全承接动作。",
                       chapter_actions={"2": "补全接伞的场景。"})
        groups = {"upstream": [], "1": [], "2": [finding]}
        self.review["findings"] = groups
        first = self.record()
        first["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        first["model_call"].update(
            finish_reason="stop", reasoning_effort="none", response_format="json_object", max_tokens=32000,
            user_prompt_sha256=auto.digest(audit.indexed_review_message(self.payload, finding_schema_version=11).encode()),
        )
        original = copy.deepcopy(first)
        parsed = auto.checked_review(first, self.scope, self.evidence)
        self.assertEqual(parsed["findings"], [dict(finding, repair_chapters=[2])])
        self.assertEqual(auto.repair.request_data(self.payload, parsed, chapter_actions=True)["allowed_chapters"], [2])
        progress = _review_progress({"planning_review": first}, 11)["planning_review"]
        self.assertEqual(progress["reported_repair_chapters"], [2])
        self.assertEqual(progress["findings"]["major"], 1)
        self.assertEqual(_review_progress({"planning_review": first}, 10)["planning_review"]["reported_status"],
                         "invalid")
        self.assertEqual(first, original)
        with self.assertRaisesRegex(RuntimeError, "requires a decision"):
            auto.verify_review(first, self.scope, self.evidence)
        flat = {**self.review, **groups}
        del flat["findings"], flat["upstream_consistent"]
        raw = json.dumps(flat)
        first["model_call"].update(raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
        for version in (11, 12, 13, 14, 15, 16):
            self.assertTrue(auto.parse_planning_report(first, version)[1])
            self.assertEqual(_review_progress({"planning_review": first}, version)["planning_review"],
                             {"reported_status": "invalid"})
        for bad in ([], {"upstream": [], "1": []}, {**groups, "3": []},
                    {"upstream": [], "2": [], "1": []}, {**groups, "2": {}},
                    {**groups, "upstream": [finding], "2": []},
                    {**groups, "1": [dict(reversed(list(finding.items())))]},
                    {**groups, "2": [dict(finding, chapter_actions={"3": "越界"})]}):
            raw = json.dumps(dict(self.review, findings=bad))
            first["model_call"].update(raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
            with self.subTest(groups=bad), self.assertRaises(RuntimeError):
                auto.checked_review(first, self.scope, self.evidence)
        raw = original["model_call"]["raw_content"].replace('"1": []', '"1": [], "1": []')
        first["model_call"].update(raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            auto.checked_review(first, self.scope, self.evidence)
        original["model_call"]["finish_reason"] = "length"
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            auto.checked_review(original, self.scope, self.evidence)

    async def test_action_scope_preserves_cited_chapter_and_replays_all_tasks(self):
        from scripts.r8_autobook_status import _review_progress

        self.repair_fixture()
        self.scope.update(structured_findings=True, check_arc_alignment=True,
                          check_source_attribution=True, finding_schema_version=9)
        refs = [{"path": f"chapters.{n}.candidate.summary", "excerpt": excerpt}
                for n, excerpt in enumerate(self.excerpts, 1)]
        self.review["findings"] = [
            dict(severity="major", evidence=refs, analysis="前章已递出，后章缺少接伞动作。",
                 chapter_actions={"2": "补上接伞动作。"}),
            dict(severity="minor", evidence=refs[1:], analysis="没有点明接的是蓝伞。",
                 chapter_actions={"2": "点明伞的颜色。"}),
        ]
        first = self.record()
        first["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        first["model_call"].update(
            finish_reason="stop", reasoning_effort="none", response_format="json_object", max_tokens=32000,
            user_prompt_sha256=auto.digest(audit.indexed_review_message(self.payload, finding_schema_version=9).encode()),
        )
        original = copy.deepcopy(first)
        report = _review_progress({"planning_review": first})["planning_review"]
        self.assertEqual(report["cited_chapters"], [1, 2])
        self.assertEqual(report["reported_repair_chapters"], [2])
        review = auto.checked_review(first, self.scope, self.evidence)
        data = auto.repair.request_data(self.payload, review, chapter_actions=True)
        self.assertEqual(data["allowed_chapters"], [2])
        order, = data["work_orders"]
        self.assertEqual(order["chapter_number"], 2)
        self.assertEqual([task["finding_index"] for task in order["tasks"]], [0, 1])
        self.assertEqual([task["evidence"] for task in order["tasks"]], [refs[1:], refs[1:]])
        self.assertEqual(data["audit"]["findings"][0]["evidence"], refs)
        change = {refs[1]["path"]: "她接过蓝伞，" + self.excerpts[1]}
        raw = json.dumps(dict(status="revised", reason="衔接递伞动作", changes=change))
        config = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                 deepseek_model=self.model, deepseek_api_key="test")
        response = SimpleNamespace(provider="deepseek", model=self.model, finish_reason="stop",
                                   content=raw, usage=None)
        with patch("app.config.settings.get_settings", return_value=config), patch(
            "app.llm.bootstrap.llm_manager.chat", AsyncMock(return_value=response)
        ) as chat:
            call = await auto.repair.generate(data, self.model)
        self.assertEqual(call["edit_prompt_version"], 7)
        self.assertEqual(json.loads(chat.await_args.args[1].messages[1].content)["work_orders"], [order])
        expected, changed = auto.repair.replay(data, call, self.model)
        self.assertEqual([c.chapter_number for c in changed], [2])
        self.assertEqual(expected["chapter_candidates"][0], self.payload["chapter_candidates"][0])
        evidence = dict(self.evidence, chapter_repair={"initial_review": first, "model_call": call})
        auto.verify_repair_history(dict(input_payload=expected, run_revision=13), self.scope, evidence)
        self.assertEqual(original, first)
        for changes in ({**change, refs[0]["path"]: "改动只作佐证的前章"},
                        {refs[1]["path"]: " ".join(self.excerpts[1])}):
            bad = json.dumps(dict(status="revised", reason="错误范围", changes=changes))
            with self.assertRaises(RuntimeError):
                auto.repair.replay(data, dict(call, raw_content=bad, raw_content_sha256=auto.digest(bad.encode())),
                                   self.model)
        downgraded = dict(call, edit_prompt_version=6, system_prompt_sha256=auto.digest(auto.repair.edit_prompt(6).encode()))
        with self.assertRaisesRegex(RuntimeError, "Unverified"):
            auto.repair.replay(data, downgraded, self.model)
        order["tasks"].pop()
        with self.assertRaisesRegex(RuntimeError, "Unverified"):
            auto.repair.replay(data, call, self.model)

    def test_action_scope_rejects_ambiguous_empty_or_unsupported_assignments(self):
        for item in (None, [], {"0": "修改"}, {"01": "修改"}, {"1": "  "}, {"1": 1}):
            with self.subTest(item=item), self.assertRaisesRegex(RuntimeError, "chapter actions"):
                auto.repair.action_chapters({"chapter_actions": item})
        for extra in ({"repair_chapters": [1]}, {"recommended_action": "改第一章"}):
            with self.assertRaisesRegex(RuntimeError, "ambiguous"):
                auto.repair.action_chapters({"chapter_actions": {"2": "补交接"}, **extra})
        self.repair_fixture()
        finding = self.review["findings"][0]
        for actions in ({}, {"2": "没有第二章的引文"}):
            finding.pop("repair_chapters")
            finding["chapter_actions"] = actions
            finding["repair_chapters"] = auto.repair.action_chapters(finding)
            with self.assertRaisesRegex(RuntimeError, "unsupported"):
                auto.repair.request_data(self.payload, self.review, chapter_actions=True)

    async def test_indexed_review_locates_each_scene_and_replays_the_actual_message(self):
        self.repair_fixture()
        self.scope.update(structured_findings=True, check_arc_alignment=True,
                          check_source_attribution=True, finding_schema_version=3)
        self.payload["chapter_candidates"][1]["candidate"].update(
            opening_state="她撑着雨伞", scene_beats=[{"order": 1, "summary": "雨停了"},
                                                   {"order": 2, "summary": "她收起雨伞"}],
            closing_state="雨伞靠在窗台", continuity_dependencies=["伞尚未归还"],
            metadata={"names": ["甲", "乙"]},
        )
        original = copy.deepcopy(self.payload)
        record = self.record()
        record["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        response = SimpleNamespace(provider="deepseek", model=self.model, finish_reason="stop",
                                   content=record["model_call"]["raw_content"], usage=None)
        config = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                 deepseek_model=self.model, deepseek_api_key="test")
        kwargs = dict(profile="custom", max_tokens=12000, require_chapter_checks=True,
                      continuity_review=True, report_repair_scope=True, check_source_attribution=True,
                      structured_findings=True, check_arc_alignment=True, finding_schema_version=3)
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, record["model_call"] = await audit._review(self.payload, **kwargs)
            with self.assertRaises(ValueError):
                await audit._review(self.payload, correction_feedback="重审", **kwargs)
        request = chat.await_args.args[1]
        message = request.messages[1].content
        self.assertIn("完整字段路径", request.messages[0].content)
        self.assertEqual(record["model_call"]["user_prompt_sha256"], auto.digest(message.encode()))
        view = json.loads(message.splitlines()[1])
        rows = dict(view["chapter_candidates"][1]["candidate"])
        base = "chapters.2.candidate."
        self.assertEqual(rows[base + "scene_beats[1].summary"], "她收起雨伞")
        self.assertEqual(rows[base + "continuity_dependencies[0]"], "伞尚未归还")
        self.assertEqual(rows[base + "metadata"], {"names": ["甲", "乙"]})
        self.assertLess(list(rows).index(base + "opening_state"), list(rows).index(base + "scene_beats[0].summary"))
        self.assertEqual(original, self.payload)
        self.assertEqual(auto.checked_review(record, self.scope, self.evidence), self.review)
        upgraded = dict(self.scope, finding_schema_version=4)
        second = {**record, "system_prompt_sha256": auto.review_prompt_hash(upgraded)}
        self.assertNotEqual(second["system_prompt_sha256"], record["system_prompt_sha256"])
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, second["model_call"] = await audit._review(
                self.payload, **dict(kwargs, finding_schema_version=4, max_tokens=32000),
            )
        deep = chat.await_args.args[1]
        self.assertEqual(deep.reasoning_effort, "medium")
        self.assertEqual(deep.response_format, "json_object")
        self.assertIn("两次独立发生", deep.messages[0].content)
        self.assertEqual(deep.messages[1].content, message)
        self.assertEqual(auto.checked_review(second, upgraded, self.evidence), self.review)
        for key in ("reasoning_effort", "response_format", "max_tokens", "user_prompt_sha256"):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "provenance"):
                auto.checked_review(dict(second, model_call={**second["model_call"], key: None}),
                                    upgraded, self.evidence)
        recovery = dict(upgraded, finding_schema_version=5)
        third = {**record, "system_prompt_sha256": auto.review_prompt_hash(recovery)}
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, third["model_call"] = await audit._review(self.payload, **dict(kwargs, finding_schema_version=5))
        self.assertEqual(chat.await_args.args[1].reasoning_effort, "none")
        self.assertEqual(chat.await_args.args[1].response_format, "json_object")
        self.assertEqual(chat.await_args.args[1].messages[1].content, message)
        self.assertEqual(auto.checked_review(third, recovery, self.evidence), self.review)
        current = dict(recovery, finding_schema_version=6)
        last = {**record, "system_prompt_sha256": auto.review_prompt_hash(current)}
        self.assertNotEqual(third["system_prompt_sha256"], last["system_prompt_sha256"])
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, last["model_call"] = await audit._review(self.payload, **dict(kwargs, finding_schema_version=6))
        request = chat.await_args.args[1]
        self.assertEqual(request.messages[1].content, message)
        template = request.messages[0].content
        self.assertNotIn('"overall_status":"review_required"', template)
        for phrase in ("实际出钱人", "最后写 summary 和 overall_status", "独立复核相对日期",
                       "修订范围", "repair_chapters", "upstream_consistent"):
            self.assertIn(phrase, template)
        self.assertEqual(auto.checked_review(last, current, self.evidence), self.review)
        for key, value in (("max_tokens", 32000), ("user_prompt_sha256", "0" * 64),
                           ("reasoning_effort", "medium"), ("response_format", None)):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "provenance"):
                auto.checked_review(dict(last, model_call={**last["model_call"], key: value}), current, self.evidence)
        extended = dict(current, finding_schema_version=7)
        full = {**record, "system_prompt_sha256": auto.review_prompt_hash(extended)}
        with patch.object(audit, "get_settings", return_value=config), patch.object(
                audit.llm_manager, "chat", AsyncMock(return_value=response)) as chat:
            _, full["model_call"] = await audit._review(
                self.payload, **dict(kwargs, finding_schema_version=7, max_tokens=32000),
            )
        request = chat.await_args.args[1]
        self.assertEqual(request.max_tokens, 32000)
        self.assertEqual(request.reasoning_effort, "none")
        self.assertEqual(request.response_format, "json_object")
        for phrase in ("实际出钱人", "20 项 chapter_checks", "不得为控制篇幅省略发现"):
            self.assertIn(phrase, request.messages[0].content)
        self.assertEqual(auto.checked_review(full, extended, self.evidence), self.review)
        with self.assertRaisesRegex(RuntimeError, "provenance"):
            auto.checked_review(
                dict(full, model_call={**full["model_call"], "max_tokens": 12000}),
                extended, self.evidence,
            )
        raw = json.dumps(dict(self.review, overall_status="review_required"))
        disputed = dict(last, model_call=dict(last["model_call"], raw_content=raw,
                                              raw_content_sha256=auto.digest(raw.encode())))
        with self.assertRaisesRegex(RuntimeError, "requires a decision"):
            auto.verify_review(disputed, current, self.evidence)
        record["model_call"].pop("user_prompt_sha256")
        with self.assertRaisesRegex(RuntimeError, "provenance"):
            auto.checked_review(record, self.scope, self.evidence)

    async def test_disjoint_supervisor_groups_require_all_calls_and_one_shared_field_limit(self):
        repair = auto.repair
        numbers = list(range(1, 8))
        rows = [dict(chapter_number=i, revision_origin="generated", candidate_revision=1,
                     candidate=dict(chapter_number=i, arc_id="a", title="原题")) for i in numbers]
        data = dict(allowed_chapters=numbers, chapter_groups=[numbers[:3], numbers[3:]],
                    book={"chapter_candidates": rows, "arc_candidates": []}, supervisor_decisions=[
                        dict(chapter_number=i, instruction=f"只改第{i}章", evidence=[
                            dict(path=f"chapters.{i}.candidate.title", excerpt="原题", must_replace=True)
                        ]) for i in numbers],
                    required_replacements={f"chapters.{i}.candidate.title": "原题" for i in numbers},
                    instruction="保留已发生的事件", audit={"findings": [
                        {"repair_chapters": numbers[:3]}, {"repair_chapters": numbers[3:]}]})
        groups = list(repair.group_requests(data))
        self.assertEqual([len(g["required_replacements"]) for g in groups], [3, 4])

        def submit(group):
            raw = json.dumps({"status": "revised", "reason": "调整标题", "changes": [
                {"path": p, "value": "新题"} for p in group["required_replacements"]]})
            return dict(provider="deepseek", model=self.model, request_model=self.model,
                        raw_content=raw, raw_content_sha256=auto.digest(raw.encode()), finish_reason="stop",
                        input_sha256=auto.digest(group), edit_prompt_version=3,
                        user_prompt_sha256=auto.digest(repair.indexed_edit_message(group).encode()),
                        system_prompt_sha256=auto.digest((repair.SYSTEM + repair.STRUCTURED_EDIT
                                                        + repair.INDEXED_CHAPTERS).encode()))

        calls = [submit(g) for g in groups]
        config = SimpleNamespace(deepseek_only=True, qwen_chat_enabled=False,
                                 deepseek_model=self.model, deepseek_api_key="test")
        current, v4 = [], []
        for group, old in zip(groups, calls):
            payload = json.loads(old["raw_content"])
            payload["changes"] = {x["path"]: x["value"] for x in payload["changes"]}
            response = SimpleNamespace(provider="deepseek", model=self.model, finish_reason="stop",
                                       content=json.dumps(payload), usage=None)
            with patch("app.config.settings.get_settings", return_value=config), patch(
                "app.llm.bootstrap.llm_manager.chat", AsyncMock(return_value=response)
            ) as chat:
                current.append(await repair.generate(group, self.model))
            message = json.loads(chat.await_args.args[1].messages[1].content)
            self.assertEqual(current[-1]["edit_prompt_version"], 5)
            v4.append(dict(old, edit_prompt_version=4, user_prompt_sha256=current[-1]["user_prompt_sha256"],
                           system_prompt_sha256=auto.digest(repair.edit_prompt(4).encode())))
            duplicate = response.content.replace('"changes": {', '"changes": {"' + next(iter(
                payload["changes"])) + '": "其他标题",')
            for bad in (old["raw_content"], duplicate, json.dumps(dict(payload, changes={})),
                        json.dumps(dict(payload, changes={**payload["changes"], "chapters.90.candidate.title": "错"}))):
                with self.assertRaises(RuntimeError):
                    repair.replay(group, dict(current[-1], raw_content=bad,
                                               raw_content_sha256=auto.digest(bad.encode())), self.model)
            self.assertEqual(len(message["book"]["chapter_candidates"]), 7)
            self.assertEqual(message["findings"], [{"repair_chapters": group["allowed_chapters"]}])
            self.assertEqual([x["chapter_number"] for x in message["work_orders"]], group["allowed_chapters"])
            self.assertEqual([p for x in message["work_orders"] for p in x["required_paths"]],
                             list(group["required_replacements"]))
            self.assertTrue(all(not x["evidence"] for x in message["work_orders"]))
            self.assertNotIn("supervisor_decisions", message)
        self.assertEqual(repair.replay(data, dict(group_calls=current), self.model),
                         repair.replay(data, dict(group_calls=calls), self.model))
        self.assertEqual(repair.replay(data, dict(group_calls=v4), self.model),
                         repair.replay(data, dict(group_calls=calls), self.model))
        for bad in ([current[0], calls[1]], [dict(current[0], user_prompt_sha256="0" * 64), current[1]]):
            with self.assertRaises(RuntimeError):
                repair.replay(data, dict(group_calls=bad), self.model)
        merged, changed = repair.replay(data, dict(group_calls=calls), self.model)
        self.assertEqual([x.chapter_number for x in changed], numbers)
        self.assertTrue(all(c["candidate_revision"] == 2 for c in merged["chapter_candidates"]))
        self.assertTrue(all(c["candidate"]["title"] == "原题" for c in rows))
        for bad in (calls[:1], calls[::-1], calls * 2, [calls[0], calls[0]]):
            with self.assertRaises(RuntimeError):
                repair.replay(data, dict(group_calls=bad), self.model)
        for bad in ([[1], numbers[1:]], [numbers, []], [numbers[:3], numbers[2:]], [numbers[:3], numbers[4:]]):
            with self.assertRaises(RuntimeError):
                repair.verify_groups(dict(data, chapter_groups=bad))
        with self.assertRaises(RuntimeError):
            repair.verify_groups(dict(data, audit={"findings": [{"repair_chapters": numbers[:2]}]}))
        with patch.object(repair, "MAX_CHANGES", 6), self.assertRaisesRegex(RuntimeError, "Combined edits"):
            repair.replay(data, dict(group_calls=calls), self.model)

    def citation_fixture(self, version=13, *, scenes=None):
        _, _, _, self.review = self.repair_fixture()
        if scenes is not None:
            self.payload["chapter_candidates"][0]["candidate"].update(scene_beats=scenes)
        self.scope.update(structured_findings=True, check_arc_alignment=True,
                          check_source_attribution=True, locate_chapter_quotes=True, finding_schema_version=version)
        self.payload["arc_candidates"] = [dict(volume_number=1, arc_number=1, path="arcs.v1.a1",
                                                candidate={"closing_state": self.excerpts[1]})]
        self.review.update(findings={"upstream": [], "1": [], "2": []}, arc_checks=[
            dict(path="arcs.v1.a1", closing_excerpt=self.excerpts[1], reason="交接完成"),
        ])
        good = self.record()
        good["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        good["model_call"].update(
            finish_reason="stop", reasoning_effort="none", response_format="json_object", max_tokens=32000,
            user_prompt_sha256=auto.digest(audit.indexed_review_message(self.payload, finding_schema_version=version).encode()),
        )
        invalid = copy.deepcopy(good)
        self.review["chapter_checks"][0]["excerpt"] = "然后" + self.excerpts[0]
        raw = json.dumps(self.review)
        invalid["model_call"].update(raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
        return invalid, good

    def test_arc_quote_index_preserves_closings_and_original_review_input(self):
        _, good = self.citation_fixture(15)
        before = copy.deepcopy(self.payload)
        index = audit._arc_quote_index(self.payload)
        self.assertEqual(json.loads(index.splitlines()[-1]), [["arcs.v1.a1", self.excerpts[1]]])
        old = audit.indexed_review_message(self.payload, finding_schema_version=14)
        new = audit.indexed_review_message(self.payload, finding_schema_version=15)
        self.assertNotIn(index, old)
        self.assertIn(index, new)
        self.assertIn(audit._canonical(audit.indexed_chapters(before)), new)
        self.assertEqual(before, self.payload)
        auto.verify_review(good, self.scope, self.evidence)
        with patch.dict(good["model_call"], user_prompt_sha256=auto.digest(old.encode())):
            with self.assertRaisesRegex(RuntimeError, "provenance"):
                auto.verify_review(good, self.scope, self.evidence)
        for state in ("", "光" * 6001, None):
            with self.subTest(state=type(state)), patch.dict(self.payload["arc_candidates"][0]["candidate"],
                                                             closing_state=state):
                self.assertEqual(audit._arc_quote_index(self.payload), "")

    def test_arc_and_chapter_evidence_must_match_their_own_fields_even_for_the_same_event(self):
        from scripts.r8_autobook_status import _review_progress

        for version in (14, 15):
            with self.subTest(version=version):
                bad, good = self.citation_fixture(version)
                self.assertIn("chapter", auto.verify_citation_failure(bad, self.scope, self.evidence).lower())
                report = json.loads(good["model_call"]["raw_content"])
                quote = "老人把雨伞借给了年轻人"
                self.payload["arc_candidates"][0]["candidate"]["turning_points"] = [{"description": quote}]
                report["arc_checks"][0]["closing_excerpt"] = quote
                report["chapter_checks"][0]["excerpt"] = quote
                raw = json.dumps(report)
                bad["input_sha256"] = auto.digest(self.payload)
                bad["input_payload"] = self.payload
                message = audit.indexed_review_message(self.payload, finding_schema_version=version)
                bad["model_call"].update(user_prompt_sha256=auto.digest(message.encode()), raw_content=raw,
                                         raw_content_sha256=auto.digest(raw.encode()))
                status = _review_progress({"planning_review": bad}, version)["planning_review"]
                self.assertEqual(status["unmatched_chapter_checks"], [1])
                self.assertEqual(status["unmatched_arc_checks"], ["arcs.v1.a1"])
                with self.assertRaisesRegex(RuntimeError, "Arc evidence"):
                    auto.verify_citation_failure(bad, self.scope, self.evidence)

    def test_indexed_citation_retry_replays_both_prompts_and_rejects_changed_or_repeated_failure(self):
        bad, good = self.citation_fixture(14)
        scope = dict(self.scope, chapter_citation_retry=True)
        retry = dict(self.evidence, first_citation_review=bad)
        auto.verify_review(good, scope, retry)
        with self.assertRaises(auto.ChapterCitationMismatch):
            auto.verify_review(bad, scope, retry)
        with self.assertRaisesRegex(RuntimeError, "original"):
            auto.verify_citation_failure(bad, scope, retry)
        previous = auto.digest(audit.indexed_review_message(self.payload, finding_schema_version=13).encode())
        for record in (bad, good):
            with patch.dict(record["model_call"], user_prompt_sha256=previous), self.assertRaisesRegex(
                    RuntimeError, "provenance"):
                auto.verify_review(good, scope, retry)

    async def test_only_unmatched_citations_get_one_fresh_review_without_edits(self):
        bad, good = self.citation_fixture()
        run = SimpleNamespace(run_id=self.evidence["run_id"], revision=12,
                              coverage=SimpleNamespace(unresolved_count=0, conflict_count=0))
        brief = SimpleNamespace(model_dump=lambda mode: self.brief)
        for enabled, second in ((False, good), (True, good), (True, bad)):
            scope = dict(self.scope, chapter_citation_retry=enabled)
            reviews = AsyncMock(side_effect=[("", bad["model_call"]), ("", second["model_call"])])
            pending = copy.deepcopy(self.evidence)
            with patch.object(auto, "sealed", return_value=scope), patch.object(audit, "_review", reviews), \
                    patch.object(audit, "_load_candidate", return_value=(self.payload, {})), \
                    patch.object(auto.repair, "generate", AsyncMock()) as edit:
                work = auto.review_before_acceptance(
                    pending, brief, run, lambda state: None, root=self.root, contract_digest=auto.digest(scope),
                )
                if enabled and second is good:
                    self.assertIs(await work, run)
                    auto.verify_review(good, scope, dict(pending, full_book_acceptance={"revision": 13}))
                    for change in (dict(first_citation_review=good), dict(chapter_repair={}),
                                   dict(first_citation_review=dict(bad, run_revision=11))):
                        with self.assertRaises(RuntimeError):
                            auto.verify_review(good, scope, dict(pending, **change))
                else:
                    with self.assertRaises(auto.ChapterCitationMismatch):
                        await work
            self.assertEqual(reviews.await_count, 2 if enabled else 1)
            if enabled:
                self.assertEqual(reviews.await_args_list[0], reviews.await_args_list[1])
                self.assertEqual(pending["first_citation_review"]["model_call"], bad["model_call"])
            edit.assert_not_awaited()

    def test_citation_recovery_requires_intact_parent_and_unchanged_book(self):
        from scripts.r8_plan_revision_branch import prepare, verify_citation_origin

        bad, good = self.citation_fixture()
        parent = dict(self.evidence, planning_review=bad, finished_at="then",
                      error={"message": "Planning review has no matching evidence for chapter 1."},
                      author_brief_sha256=self.scope["input_sha256"], autobook_contract_sha256=auto.digest(self.scope))
        save_edition_evidence(self.root / "authorization.json", dict(self.scope), create_only=False)
        self.write(self.source, parent)
        self.storage()
        decision = dict(recover_chapter_citation=True, parent_sha256=auto.digest(self.source.read_bytes()),
                        planning_id="plan-2", edition_id="book-2", expires_at=self.expiry)
        target = self.base / "r8_test_citation_recovery" / "r8_book"
        with patch("scripts.r8_plan_revision_branch._load_candidate", return_value=(self.payload, {})):
            scope, evidence, data = prepare(self.root, target, decision)
            self.assertEqual(data, {"book": self.payload})
            for changes in (dict(edits=[]), dict(parent_sha256="x"), dict(planning_id="book-1")):
                with self.assertRaises(RuntimeError):
                    prepare(self.root, target, dict(decision, **changes))
        verified = dict(good, planning_id="plan-2")
        auto.verify_review(verified, scope, evidence)
        from scripts.r8_autobook_status import _review_progress

        status = _review_progress(dict(evidence, planning_review=verified), 13)
        self.assertEqual(status["first_citation_review"]["unmatched_chapter_checks"], [1])
        self.assertEqual(status["planning_review"]["unmatched_chapter_checks"], [])
        self.assertNotIn(self.excerpts[0], str(status))
        changed = dict(scope, review_recovery=dict(scope["review_recovery"], parent_sha256="f" * 64))
        with self.assertRaises(RuntimeError):
            verify_citation_origin(changed, evidence, verified)
        for changes in (dict(chapter_repair={}), dict(user_id="x"), dict(events=[{}])):
            with self.assertRaises(RuntimeError):
                verify_citation_origin(scope, dict(evidence, **changes), verified)
        for changes in (dict(input_payload={}), dict(run_revision=13)):
            with self.assertRaises(RuntimeError):
                verify_citation_origin(scope, evidence, dict(verified, **changes))
        with self.assertRaises(RuntimeError):
            auto.verify_citation_failure(good, self.scope, parent)
        for changes in (dict(chapter_checks=[]), dict(overall_status="review_required"),
                        dict(arc_checks=[]), dict(unresolved_requirements=["REQ-1"])):
            raw = json.dumps(dict(self.review, **changes))
            updated = dict(bad["model_call"], raw_content=raw, raw_content_sha256=auto.digest(raw.encode()))
            with self.assertRaises(RuntimeError):
                auto.verify_citation_failure(dict(bad, model_call=updated), self.scope, parent)

        # A quotation error in chapter 1 must not hide a substantive failure later on.
        changed = copy.deepcopy(bad)
        changed["input_payload"]["chapter_candidates"][1]["candidate"].update(
            closing_state="阿平明早来取行李。", continuity_dependencies=["期限为明早来取行李。"],
            scene_beats=[{"summary": "当夜，阿平明早来取行李。"}, {"summary": "次日清早，阿平明早来取行李。"}],
        )
        changed["input_sha256"] = auto.digest(changed["input_payload"])
        changed["model_call"]["user_prompt_sha256"] = auto.digest(audit.indexed_review_message(
            changed["input_payload"], finding_schema_version=13,
        ).encode())
        with self.assertRaisesRegex(RuntimeError, "deadline conflict at 2"):
            auto.verify_citation_failure(changed, self.scope, parent)

    def test_empty_review_recovery_binds_original_and_forbids_new_edits(self):
        from scripts.r8_plan_revision_branch import verify_empty_origin

        self.repair_fixture()
        self.scope.update(finding_schema_version=4, structured_findings=True, check_source_attribution=True,
                          check_arc_alignment=True, locate_chapter_quotes=True)
        first = self.record()
        first["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        first["model_call"].update(
            raw_content="", raw_content_sha256=auto.digest(b""), finish_reason="length", max_tokens=32000,
            reasoning_effort="medium", response_format="json_object", usage={"completion_tokens": 32000},
            user_prompt_sha256=auto.digest(audit.indexed_review_message(self.payload).encode()),
        )
        old = dict(self.evidence, planning_review=first, error={"type": "JSONDecodeError"}, finished_at="then",
                   author_brief_sha256=self.scope["input_sha256"], autobook_contract_sha256=auto.digest(self.scope))
        new = dict(self.scope, workspace="/new", planning_id="other-plan", edition_id="other-book",
                   finding_schema_version=5, review_recovery={"parent_digest": auto.digest(old)})
        evidence = dict(self.evidence, author_brief_sha256=self.scope["input_sha256"],
                        empty_review_origin={"scope": self.scope, "checkpoint": old})
        original = copy.deepcopy(first)
        verify_empty_origin(new, evidence, original)
        auto.verify_repair_history(original, new, evidence)
        for edit in ({"finish_reason": "stop"}, {"raw_content": " "}, {"usage": {"completion_tokens": 3}},
                     {"raw_content": '{"overall_status":"review_required"}'}, {"user_prompt_sha256": "changed"}):
            parent = copy.deepcopy(old)
            call = parent["planning_review"]["model_call"]
            call.update(edit)
            call["raw_content_sha256"] = auto.digest(call["raw_content"].encode())
            changed = dict(evidence, empty_review_origin=dict(scope=self.scope, checkpoint=parent))
            scope = dict(new, review_recovery={"parent_digest": auto.digest(parent)})
            with self.subTest(edit=edit), self.assertRaises(RuntimeError):
                verify_empty_origin(scope, changed, original)
        for key in ("chapter_repair", "full_book_acceptance", "empty_review_origin"):
            parent = {**old, key: {}}
            changed = dict(evidence, empty_review_origin=dict(scope=self.scope, checkpoint=parent))
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                verify_empty_origin(dict(new, review_recovery={"parent_digest": auto.digest(parent)}), changed, original)
        with self.assertRaises(RuntimeError):
            verify_empty_origin(new, evidence, dict(first, run_revision=99))
        with self.assertRaises(RuntimeError):
            verify_empty_origin(new, evidence, dict(first, input_payload={}))

    def test_supervised_repair_replays_original_and_requires_every_issue_and_direct_citations(self):
        from scripts.r8_plan_revision_branch import branch_data

        self.repair_fixture()
        self.payload.update(
            story_bible_candidate={"rules": ["只允许雨中借伞"]},
            novel_plan_candidate={}, compilation={}, arc_candidates=[{"path": "arcs.v1.a1", "candidate": {}}],
        )
        self.review["findings"][0]["evidence"].append({
            "path": "story_bible_candidate.rules[0]", "excerpt": "只允许雨中借伞",
        })
        self.review["findings"][0]["repair_chapters"] = [1, 2]
        initial = self.record()
        initial["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        initial["model_call"]["finish_reason"] = "stop"
        parent = dict(self.evidence, author_brief_sha256=self.scope["input_sha256"],
                      autobook_contract_sha256=auto.digest(self.scope), finished_at="stopped",
                      error={"message":"declined"}, planning_review=initial)
        decisions = [{"chapter_number":1, "instruction":"交代借伞缘由。",
                      "evidence":[{"path":"chapters.1.candidate.summary", "excerpt":self.excerpts[0]}]}]
        branch = {**self.scope, "planning_id":"plan-B", "edition_id":"edition-B",
                  "workspace":str(self.base/"r8_other"/"r8_book"),
                  "review_branch":{"parent_digest":auto.digest(parent), "edits":decisions}}
        evidence = {**self.evidence, "author_brief_sha256":self.scope["input_sha256"],
                    "chapter_repair":{"parent_checkpoint":parent,"parent_scope":self.scope,
                                      "initial_review":initial}}
        before = copy.deepcopy(parent)
        data = branch_data(branch, evidence)
        self.assertEqual(data["allowed_chapters"], [1])
        self.assertEqual(data["audit"]["findings"], self.review["findings"])
        self.assertEqual(parent, before)
        marked = copy.deepcopy(branch)
        ref = marked["review_branch"]["edits"][0]["evidence"][0]
        ref["must_replace"] = True
        self.assertEqual(branch_data(marked, evidence)["required_replacements"], {ref["path"]:ref["excerpt"]})
        for incorrect in (1, False, "yes"):
            ref["must_replace"] = incorrect
            with self.assertRaisesRegex(RuntimeError, "unique local"):
                branch_data(marked, evidence)
        with self.assertRaisesRegex(RuntimeError, "original"):
            branch_data(dict(branch, edition_id=self.scope["edition_id"]), evidence)
        for change in ({"chapter_number":2}, {"evidence":[]},
                       {"evidence":[{"path":"chapters.1.candidate.summary","excerpt":"没有这把伞"}]}):
            item = {**decisions[0], **change}
            scope = {**branch,"review_branch":{**branch["review_branch"],"edits":[item]}}
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                branch_data(scope, evidence)
        altered = copy.deepcopy(evidence)
        altered["chapter_repair"]["parent_checkpoint"]["error"] = None
        with self.assertRaisesRegex(RuntimeError, "original"):
            branch_data(branch, altered)
        self.review["findings"][0]["repair_chapters"] = [2]
        revised = self.record()
        revised["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        revised["model_call"]["finish_reason"] = "stop"
        parent["planning_review"] = evidence["chapter_repair"]["initial_review"] = revised
        branch["review_branch"]["parent_digest"] = auto.digest(parent)
        with self.assertRaisesRegex(RuntimeError, "Every original finding"):
            branch_data(branch, evidence)
        self.review["findings"][0]["repair_chapters"] = [1]
        self.review["findings"][0]["evidence"][0]["path"] = "chapters.1.candidate.title"
        misplaced = self.record()
        misplaced["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        misplaced["model_call"]["finish_reason"] = "stop"
        parent["planning_review"] = evidence["chapter_repair"]["initial_review"] = misplaced
        branch["locate_chapter_quotes"] = True
        branch["review_branch"]["parent_digest"] = auto.digest(parent)
        with self.assertRaisesRegex(RuntimeError, "unsupported evidence"):
            branch_data(branch, evidence)
        self.scope["locate_chapter_quotes"] = True
        parent["autobook_contract_sha256"] = auto.digest(self.scope)
        branch["review_branch"]["parent_digest"] = auto.digest(parent)
        before = copy.deepcopy(parent)
        corrected = branch_data(branch, evidence)
        self.assertEqual(corrected["quote_path_corrections"][0]["new_path"], "chapters.1.candidate.summary")
        self.assertEqual(corrected["audit"]["findings"][0]["evidence"][0], decisions[0]["evidence"][0])
        self.assertEqual(parent, before)

    def test_fixed_profile_v2_branch_keeps_unresolved_review_and_binds_direct_chapter_decisions(self):
        from scripts.r8_plan_revision_branch import branch_data

        for item in self.payload["chapter_candidates"]:
            item["candidate_revision"] = 1
            item["candidate"].update(arc_id="arc", chapter_number=item["chapter_number"], title="雨伞")
        first_ref = {"path": "chapters.1.candidate.summary", "excerpt": self.excerpts[0]}
        second_ref = {"path": "chapters.2.candidate.summary", "excerpt": self.excerpts[1]}
        self.review = {
            "overall_status": "review_required", "summary": "两处衔接需局部补清。", "chapter_checks": [
                {"chapter_number": i, "excerpt": excerpt, "reason": "本章范围明确。"}
                for i, excerpt in enumerate(self.excerpts, 1)
            ],
            "findings": [
                {"severity": "major", "category": "continuity", "requirement_ids": ["REQ-001"],
                 "analysis": "第2章的交接范围没有对应第1章约定。",
                 "recommended_action": "补清第2章实际执行的范围核对。",
                 "evidence": [first_ref, second_ref]},
                {"severity": "major", "category": "evidence_boundary", "requirement_ids": ["REQ-002"],
                 "analysis": "第2章未明确未核实项的记录方式。",
                 "recommended_action": "保留未核实项并标明其仍未确认。",
                 "evidence": [second_ref]},
            ],
            "unresolved_requirements": [{"requirement_id": "REQ-002", "reason": "第2章记录边界待补清。"}],
        }
        old = {**self.scope, "profile": "realism", "policy": "all_chapters_grounded_v2",
               "input_sha256": "a" * 64}
        for key in ("structured_findings", "finding_schema_version", "locate_chapter_quotes",
                    "chapter_citation_retry", "check_source_attribution", "check_arc_alignment"):
            old.pop(key, None)
        self.payload["book_brief"] = {key: value for key, value in old["brief"].items()
                                      if key != "expected_project_revision"}
        raw = json.dumps(self.review, ensure_ascii=False)
        initial = {
            "planning_id": old["planning_id"], "input_payload": self.payload,
            "input_sha256": auto.digest(self.payload), "run_revision": 12,
            "system_prompt_sha256": auto.review_prompt_hash(old),
            "model_call": {"provider": "deepseek", "model": self.model, "request_model": self.model,
                           "finish_reason": "stop", "raw_content": raw,
                           "raw_content_sha256": auto.digest(raw.encode())},
        }
        parent = {**self.evidence, "profile": "realism", "fixture_digest": old["input_sha256"],
                  "source_brief_sha256": auto.digest(self.payload["book_brief"]),
                  "autobook_contract_sha256": auto.digest(old), "finished_at": "stopped",
                  "error": {"message": "Planning review requires a decision.", "type": "RuntimeError"},
                  "planning_review": initial}
        edits = [
            {"chapter_number": 1, "instruction": "在第1章保留原先限定，并明确它对第2章的前置约束。",
             "evidence": [first_ref]},
            {"chapter_number": 2, "instruction": "补充到场范围核验，并明确未确认项仍是缺口。",
             "evidence": [second_ref]},
        ]
        branch = {**old, "workspace": str(self.base / "r8_fixed_branch" / "r8_book"),
                  "planning_id": "branch-plan", "edition_id": "branch-book",
                  "review_branch": {"parent_digest": auto.digest(parent), "edits": edits}}
        evidence = {**parent, "autobook_contract_sha256": auto.digest(branch)}
        result = branch_data(branch, {**evidence, "supervised_revision": {
            "parent_checkpoint": parent, "parent_scope": old, "initial_review": initial,
        }})
        self.assertEqual(result["allowed_chapters"], [1, 2])
        self.assertEqual([finding["repair_chapters"] for finding in result["audit"]["findings"]], [[1, 2], [2]])
        self.assertEqual(result["audit"]["unresolved_requirements"], self.review["unresolved_requirements"])
        self.assertEqual(result["audit"]["findings"][0]["chapter_actions"], {
            "1": edits[0]["instruction"], "2": edits[1]["instruction"],
        })
        with self.assertRaisesRegex(RuntimeError, "directly cited local revision decision"):
            changed = copy.deepcopy(result["audit"])
            changed["unresolved_requirements"] = [{"requirement_id": "REQ-999", "reason": "未指向任何发现。"}]
            from scripts.r8_plan_revision_branch import _legacy_actions
            _legacy_actions(changed, edits)
        with self.assertRaisesRegex(RuntimeError, "blocking"):
            from scripts.r8_plan_revision_branch import branch_review
            blocked = copy.deepcopy(self.review)
            blocked["findings"][0]["severity"] = "blocking"
            bad_raw = json.dumps(blocked, ensure_ascii=False)
            bad = {**initial, "model_call": {**initial["model_call"], "raw_content": bad_raw,
                                                     "raw_content_sha256": auto.digest(bad_raw.encode())}}
            branch_review(bad, old, {**parent, "planning_review": bad})

    def test_fixed_realism_structured_review_branch_preserves_legacy_scope_and_citations(self):
        from scripts.r8_plan_revision_branch import branch_data, branch_review

        self.repair_fixture()
        self.scope.update(
            profile="realism", check_source_attribution=True, check_arc_alignment=True,
            locate_chapter_quotes=True, structured_findings=True,
            finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            input_sha256="a" * 64,
        )
        self.payload["book_brief"] = {
            key: value for key, value in self.scope["brief"].items()
            if key != "expected_project_revision"
        }
        finding = self.review["findings"][0]
        finding.update(
            requirement_ids=["REQ-001"],
            chapter_actions={"1": "补明携带和交接依据。"},
            evidence=[{
                "path": "chapters.1.candidate.summary", "excerpt": self.excerpts[0],
            }],
        )
        finding.pop("repair_chapters", None)
        self.review.update(
            overall_status="review_required", unresolved_requirements=[{
                "requirement_id": "REQ-001", "reason": "第1章交接依据需要补明。",
            }],
            findings={"upstream": [], "1": [finding], "2": []},
        )
        initial = self.record()
        initial["system_prompt_sha256"] = auto.review_prompt_hash(self.scope)
        initial["model_call"].update(
            finish_reason="stop", reasoning_effort="none", response_format="json_object", max_tokens=32000,
            user_prompt_sha256=auto.digest(audit.indexed_review_message(
                self.payload, finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
            ).encode()),
        )
        old = copy.deepcopy(self.scope)
        parent = {
            **self.evidence, "profile": "realism", "fixture_digest": old["input_sha256"],
            "source_brief_sha256": auto.digest(self.payload["book_brief"]),
            "autobook_contract_sha256": auto.digest(old), "finished_at": "stopped",
            "error": {"message": "Planning review requires a decision.", "type": "RuntimeError"},
            "planning_review": initial,
        }
        edit = {
            "chapter_number": 1, "instruction": "补明第1章的交接依据。",
            "evidence": [{"path": "chapters.1.candidate.summary", "excerpt": self.excerpts[0]}],
        }
        scope = {
            **old, "workspace": str(self.base / "r8_realism_branch" / "r8_book"),
            "planning_id": "branch-plan", "edition_id": "branch-book",
            "review_branch": {"parent_digest": auto.digest(parent), "edits": [edit]},
        }
        evidence = {**parent, "autobook_contract_sha256": auto.digest(scope)}
        history = {"parent_checkpoint": parent, "parent_scope": old, "initial_review": initial}
        proposal = branch_data(scope, {**evidence, "supervised_revision": history})
        self.assertEqual(proposal["allowed_chapters"], [1])
        self.assertEqual(proposal["audit"]["findings"][0]["chapter_actions"], {"1": edit["instruction"]})
        self.assertEqual(len(proposal["audit"]["unresolved_requirements"]), 1)

        revised_value = "她向他借伞，" + self.excerpts[0]
        raw = json.dumps({
            "status": "revised", "reason": "补明第1章的交接依据。",
            "changes": {"chapters.1.candidate.summary": revised_value},
        }, ensure_ascii=False)
        call = {
            "provider": "deepseek", "model": self.model, "request_model": self.model,
            "finish_reason": "stop", "raw_content": raw,
            "raw_content_sha256": auto.digest(raw.encode()), "input_sha256": auto.digest(proposal),
            "system_prompt_sha256": auto.digest(auto.repair.edit_prompt(6).encode()),
            "user_prompt_sha256": auto.digest(auto.repair.indexed_edit_message(proposal).encode()),
            "edit_prompt_version": 6,
        }
        history["model_call"] = call
        repaired, _ = auto.repair.replay(proposal, call, self.model, include_revision_origins=False)
        terminal_raw = json.dumps({
            "overall_status": "review_required", "summary": "仍需明确保留未核实项。",
            "upstream_consistent": True,
            "findings": {"upstream": [], "1": [finding], "2": []},
            "unresolved_requirements": [{
                "requirement_id": "REQ-001", "reason": "未核实项仍须留在计划中。",
            }],
        }, ensure_ascii=False)
        terminal = {
            **initial, "input_payload": repaired, "input_sha256": auto.digest(repaired), "run_revision": 13,
            "model_call": {
                "provider": "deepseek", "model": self.model, "request_model": self.model,
                "finish_reason": "stop", "raw_content": terminal_raw,
                "raw_content_sha256": auto.digest(terminal_raw.encode()),
                "user_prompt_sha256": auto.digest(audit.indexed_review_message(
                    repaired, finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
                ).encode()),
                "reasoning_effort": "none", "response_format": "json_object", "max_tokens": 32000,
            },
        }
        terminal_review = branch_review(
            terminal, old, {**parent, "planning_review": terminal}, allow_unresolved=True,
        )
        self.assertEqual(terminal_review["overall_status"], "review_required")

        with self.assertRaisesRegex(RuntimeError, "blocking"):
            blocked = copy.deepcopy(self.review)
            blocked["findings"]["1"][0]["severity"] = "blocking"
            raw = json.dumps(blocked, ensure_ascii=False)
            invalid = {**initial, "model_call": {**initial["model_call"], "raw_content": raw,
                                                  "raw_content_sha256": auto.digest(raw.encode())}}
            branch_review(invalid, old, {**parent, "planning_review": invalid})

    def test_supervised_branch_after_automatic_edit_replays_both_rounds_and_rejects_drift(self):
        from scripts.r8_plan_revision_branch import branch_data

        self.scope.update(structured_findings=True, check_arc_alignment=True, check_source_attribution=True)
        data, call, first, final = self.repair_fixture(misplaced_quote=True)
        self.payload, _ = auto.repair.replay(data, call, self.model)
        self.review["findings"][0].update(
            analysis="再核实借伞的时间", evidence=[{
                "path": "chapters.1.candidate.summary", "excerpt": "她向他借伞，" + self.excerpts[0],
            }],
        )
        latest = self.record()
        latest.update(run_revision=13, system_prompt_sha256=auto.review_prompt_hash(self.scope))
        latest["model_call"]["finish_reason"] = "stop"
        previous = dict(initial_review=first, model_call=call, quote_path_corrections=data["quote_path_corrections"])
        parent = dict(self.evidence, author_brief_sha256=self.scope["input_sha256"],
                      autobook_contract_sha256=auto.digest(self.scope), finished_at="stopped",
                      error={"message":"declined"}, planning_review=latest, chapter_repair=previous)
        edit = dict(chapter_number=1, instruction="保留借伞缘由，说明发生时间。",
                    evidence=self.review["findings"][0]["evidence"])
        branch = dict(self.scope, planning_id="branch-plan", edition_id="branch-book", workspace="other",
                      review_branch=dict(parent_digest=auto.digest(parent), edits=[edit],
                                         parent_repair_sha256=auto.digest(previous)))
        history = dict(parent_checkpoint=parent, parent_scope=self.scope, initial_review=latest)
        evidence = dict(self.evidence, author_brief_sha256=self.scope["input_sha256"], chapter_repair=history)
        with self.assertRaisesRegex(RuntimeError, "unedited"):
            auto.repair.request_data(self.payload, self.review)
        proposal = branch_data(branch, evidence)
        self.assertEqual(proposal["book"], self.payload)
        self.assertEqual(proposal["allowed_chapters"], [1])
        raw = json.loads(call["raw_content"])
        raw["changes"][0]["value"] = "昨夜她向他借伞，" + self.excerpts[0]
        text = json.dumps(raw)
        history["model_call"] = dict(call, raw_content=text, raw_content_sha256=auto.digest(text.encode()),
                                     input_sha256=auto.digest(proposal))
        self.payload, _ = auto.repair.replay(proposal, history["model_call"], self.model)
        self.assertEqual(self.payload["chapter_candidates"][0]["candidate_revision"], 3)
        terminal = dict(latest, input_payload=self.payload, input_sha256=auto.digest(self.payload), run_revision=14)
        auto.verify_repair_history(terminal, branch, evidence)
        for fault in ("missing", "digest", "path", "reply", "revision", "nested", "later_input"):
            with self.subTest(fault):
                test, proof = copy.deepcopy((branch, evidence))
                prior = proof["chapter_repair"]["parent_checkpoint"]
                before = prior["chapter_repair"]
                decision = test["review_branch"]
                if fault == "missing":
                    decision.pop("parent_repair_sha256")
                elif fault == "digest":
                    decision["parent_repair_sha256"] = "0" * 64
                elif fault == "path":
                    before.pop("quote_path_corrections")
                elif fault == "reply":
                    before["model_call"]["raw_content"] += " "
                elif fault == "revision":
                    prior["planning_review"]["run_revision"] += 1
                elif fault == "nested":
                    before["parent_checkpoint"] = {}
                else:
                    record = prior["planning_review"]
                    record["input_payload"]["chapter_candidates"][1]["candidate"]["title"] = "未授权"
                    record["input_sha256"] = auto.digest(record["input_payload"])
                if fault not in ("missing", "digest"):
                    decision.update(parent_digest=auto.digest(prior), parent_repair_sha256=auto.digest(before))
                with self.assertRaises(RuntimeError):
                    auto.verify_repair_history(terminal, test, proof)

    def test_review_pass_cannot_override_a_fixed_scene_viewpoint(self):
        self.brief["pov_strategy"] = "第三人称限知，始终跟随何雨。"
        self.scope["brief"]["pov_strategy"] = self.brief["pov_strategy"]
        self.evidence["source_brief_sha256"] = auto.digest(self.brief)
        self.payload["story_bible_candidate"] = {
            "characters": [{"canonical_name": "何雨", "aliases": ["小雨"]}, {"canonical_name": "周星"}],
        }
        scene = {"character_ids": ["周星"], "summary": "周星独自出门。"}
        self.payload["chapter_candidates"][1]["candidate"].update(pov_character_name="何雨", scene_beats=[scene])
        with self.assertRaisesRegex(RuntimeError, r"viewpoint conflict at 2: scene_beats\[0\]"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        scene.update(character_ids=["小雨", "周星"], summary="周星告诉小雨自己独自出门。")
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_review_pass_cannot_override_a_deadline_in_plot_arc_or_scene(self):
        self.brief["ending_constraint"] = "租期在展会后到期。"
        self.payload["book_brief"] = self.brief
        self.evidence["source_brief_sha256"] = auto.digest(self.brief)
        first = {"title": "交涉", "summary": "双方讨论租约。", "target_chapter": 1}
        self.payload["novel_plan_candidate"] = {"main_plot": [
            first, {"title": "展会", "summary": "展会如期举行。", "target_chapter": 2},
        ]}
        arc = {"target_chapter_end": 1, "summary": "租期未到。"}
        self.payload["arc_candidates"] = [{"path": "arcs.v1.a1", "candidate": arc}]
        scene = {"summary": "租期届满时她会归还钥匙。"}
        self.payload["chapter_candidates"][0]["candidate"]["scene_beats"] = [scene]
        auto.verify_review(self.record(), self.scope, self.evidence)
        for label, field in (("Plot", first), ("Arc", arc), ("Chapter", scene)):
            with self.subTest(label=label):
                prior = field["summary"]
                field["summary"] = "租期届满，她归还钥匙。"
                with self.assertRaisesRegex(RuntimeError, label + " deadline conflict"):
                    auto.verify_review(self.record(), self.scope, self.evidence)
                field["summary"] = prior

    def test_status_reports_all_unmatched_pass_checks_without_rewriting_or_quoting(self):
        from scripts.r8_autobook_status import _review_progress

        checks = self.review["chapter_checks"]
        for values, missing in (
            (checks, []), (checks[::-1], [1, 2]), (checks[:1], [2]), ([], [1, 2]),
            ([None, checks[1]], [1]), ([dict(checks[0], reason=" "), checks[1]], [1]),
            ([dict(check, excerpt="原来这并不是同一把雨伞") for check in checks], [1, 2]),
        ):
            self.review["chapter_checks"] = values
            plan = {"planning_review": self.record()}
            before = copy.deepcopy(plan)
            report = _review_progress(plan)["planning_review"]
            self.assertEqual(report["reported_status"], "pass")
            self.assertEqual(report["chapter_check_count"], len(values))
            self.assertEqual(report["unmatched_chapter_checks"], missing)
            self.assertNotIn(self.excerpts[0], str(report))
            self.assertEqual(before, plan)
            if missing:
                with self.assertRaises(RuntimeError):
                    auto.verify_review(plan["planning_review"], self.scope, self.evidence)

    def test_status_distinguishes_initial_findings_from_a_new_full_review(self):
        from scripts.r8_autobook_status import _review_progress

        data, call, first, final = self.repair_fixture()
        plan = {"planning_review": first, "chapter_repair": {"initial_review": first}}
        pending = _review_progress(plan)
        self.assertEqual(pending["planning_review"]["findings"], {"major": 1, "minor": 0, "blocking": 0})
        self.assertEqual(pending["planning_review"]["cited_chapters"], [1])
        self.assertEqual(pending["planning_review"]["unmatched_citations"], [])
        self.assertNotIn("revised_planning_review", pending)
        self.assertNotIn(self.excerpts[0], str(pending))
        self.payload, _ = auto.repair.replay(data, call, self.model)
        self.review = final
        plan["chapter_repair"]["model_call"] = call
        plan["planning_review"] = self.record()
        updated = _review_progress(plan)
        self.assertTrue(updated["repair_response_received"])
        self.assertEqual(updated["revised_planning_review"]["reported_status"], "pass")
        self.assertNotIn("accepted_chapters", updated)
        plan["planning_review"]["model_call"]["raw_content"] = "{}"
        with self.assertRaisesRegex(RuntimeError, "changed"):
            _review_progress(plan)

    def test_status_does_not_attribute_quotes_to_the_wrong_chapter_or_expose_text(self):
        from scripts.r8_autobook_status import _review_progress

        self.repair_fixture()
        refs = self.review["findings"][0]["evidence"]
        refs.extend([{"path": "chapters.2.candidate.summary", "excerpt": self.excerpts[0]},
                     {"path": "book_brief.premise", "excerpt": self.brief["premise"]}, None])
        plan = {"planning_review": self.record()}
        original = copy.deepcopy(plan)
        report = _review_progress(plan)["planning_review"]
        self.assertEqual(report["reported_status"], "review_required")
        self.assertEqual(report["findings"]["major"], 1)
        self.assertEqual(report["unmatched_citations"], [
            {"finding_index": 0, "evidence_index": 1}, {"finding_index": 0, "evidence_index": 3},
        ])
        self.assertEqual(report["cited_chapters"], [1])
        self.assertEqual(original, plan)
        self.assertNotIn(self.excerpts[0], str(report))
        self.assertNotIn(self.brief["premise"], str(report))

    async def test_live_local_repair_must_pass_a_second_full_read_and_replay(self):
        await self.assert_live_repair(misplaced_quote=False)

    async def test_live_repair_replays_unique_quote_from_raw_review_and_checks_history(self):
        await self.assert_live_repair(misplaced_quote=True)

    async def test_realism_local_repair_requires_and_replays_a_second_full_review(self):
        from unittest.mock import Mock

        _, repair_call, _, _ = self.repair_fixture()
        self.scope.update(
            profile="realism", check_source_attribution=True, check_arc_alignment=True,
            locate_chapter_quotes=True, structured_findings=True,
            finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
        )
        self.evidence.update(profile="realism", autobook_contract_sha256=auto.digest(self.scope))
        self.payload["arc_candidates"] = [{
            "path": "arcs.v1.a1", "volume_number": 1, "arc_number": 1,
            "candidate": {"closing_state": self.excerpts[1]},
        }]
        finding = copy.deepcopy(self.review["findings"][0])
        finding["chapter_actions"] = {"1": "补清借伞关系并与后续归还保持一致。"}
        finding.pop("repair_chapters")
        first_report = {
            "overall_status": "review_required", "summary": "交接依据需要补明。",
            "upstream_consistent": True, "unresolved_requirements": [],
            "findings": {"upstream": [], "1": [finding], "2": []},
        }
        checked_first = {**first_report, "findings": [{
            **finding, "repair_chapters": auto.repair.action_chapters(finding),
        }]}
        repair_data = auto.repair.request_data(
            self.payload, checked_first, locate=True, chapter_actions=True,
        )
        revised_value = "她向他借伞，" + self.excerpts[0]
        repair_raw = json.dumps({
            "status": "revised", "reason": "补清借伞关系并与后续归还保持一致。",
            "changes": {"chapters.1.candidate.summary": revised_value},
        }, ensure_ascii=False)
        repair_call.update(
            raw_content=repair_raw, raw_content_sha256=auto.digest(repair_raw.encode()),
            input_sha256=auto.digest(repair_data), edit_prompt_version=7,
            system_prompt_sha256=auto.digest(auto.repair.edit_prompt(7).encode()),
            user_prompt_sha256=auto.digest(auto.repair.indexed_edit_message(repair_data).encode()),
        )
        expected, _ = auto.repair.replay(repair_data, repair_call, self.model)

        final_review = {
            "overall_status": "pass", "summary": "逐章因果和人物状态均可核验。",
            "upstream_consistent": True,
            "findings": {"upstream": [], "1": [], "2": []},
            "unresolved_requirements": [],
            "arc_checks": [{
                "path": "arcs.v1.a1", "closing_excerpt": self.excerpts[1],
                "reason": "本弧收束与两章交接一致。",
            }],
            "chapter_checks": [
                {"chapter_number": i, "excerpt": excerpt, "reason": "本章状态与相邻动作一致。"}
                for i, excerpt in enumerate(self.excerpts, 1)
            ],
        }

        def review_call(payload, report):
            raw = json.dumps(report, ensure_ascii=False)
            return {
                "provider": "deepseek", "model": self.model, "request_model": self.model,
                "finish_reason": "stop", "raw_content": raw,
                "raw_content_sha256": auto.digest(raw.encode()),
                "user_prompt_sha256": auto.digest(audit.indexed_review_message(
                    payload, finding_schema_version=auto.CURRENT_FINDING_SCHEMA_VERSION,
                ).encode()),
                "reasoning_effort": "none", "response_format": "json_object", "max_tokens": 32000,
            }

        first_call = review_call(self.payload, first_report)
        second_call = review_call(expected, final_review)
        reviewer = AsyncMock(side_effect=[("", first_call), ("", second_call)])
        run = SimpleNamespace(
            run_id=self.evidence["run_id"], novel_id=self.evidence["novel_id"], user_id="test-owner",
            revision=12, coverage=SimpleNamespace(unresolved_count=0, conflict_count=0),
        )
        updated = copy.copy(run)
        updated.revision += 1
        validation = SimpleNamespace(
            error_count=0, all_coordinates_ready=True, requires_unresolved_confirmation=False,
            compilation_revision=1, acceptance_allowed=True,
            model_dump=lambda mode: self.evidence["validation"],
        )
        service = Mock()
        service.preview_chapter_replacements.return_value = validation
        service.validate_full_book_blueprint.return_value = validation
        service.update_chapter_candidate.return_value.run = updated
        brief = SimpleNamespace(model_dump=lambda mode: self.brief)
        with patch.object(auto, "sealed", return_value=self.scope), \
                patch.object(audit, "_review", reviewer), \
                patch.object(auto.repair, "generate", AsyncMock(return_value=repair_call)) as edit, \
                patch.object(audit, "_load_candidate", side_effect=[
                    (self.payload, {}), (self.payload, {}), (self.payload, {}),
                    (expected, {}), (expected, {}),
                ]):
            result = await auto.review_before_acceptance(
                self.evidence, brief, run, lambda value: None, root=self.root,
                contract_digest=auto.digest(self.scope), service=service,
            )

        self.assertEqual(result, updated)
        self.assertEqual(
            self.evidence["planning_review"]["review_prompt_version"], audit.REALISM_PROMPT_VERSION,
        )
        self.assertEqual(reviewer.await_count, 2)
        edit.assert_awaited_once_with(repair_data, self.model)
        self.assertEqual(reviewer.await_args_list[0].kwargs["profile"], "realism")
        self.assertTrue(reviewer.await_args_list[0].kwargs["structured_findings"])
        self.assertEqual(self.evidence["planning_review"]["input_payload"], expected)
        auto.verify_review(self.evidence["planning_review"], self.scope, self.evidence)

    async def assert_live_repair(self, *, misplaced_quote):
        from unittest.mock import Mock

        data, call, first, final = self.repair_fixture(misplaced_quote=misplaced_quote)
        expected, changes = auto.repair.replay(data, call, self.model)
        self.assertEqual([c.chapter_number for c in changes], [1])
        self.review = final
        last = self.record()["model_call"]
        last["finish_reason"] = "stop"
        run = SimpleNamespace(run_id=self.evidence["run_id"], novel_id=self.evidence["novel_id"], user_id="test-owner",
                              revision=12, coverage=SimpleNamespace(unresolved_count=0, conflict_count=0))
        updated = copy.copy(run)
        updated.revision += 1
        validation = SimpleNamespace(error_count=0, all_coordinates_ready=True,
                                     requires_unresolved_confirmation=False, compilation_revision=1,
                                     acceptance_allowed=True, model_dump=lambda mode: self.evidence["validation"])
        service = Mock()
        service.preview_chapter_replacements.return_value = validation
        service.validate_full_book_blueprint.return_value = validation
        service.update_chapter_candidate.return_value.run = updated
        brief = SimpleNamespace(model_dump=lambda mode: self.brief)
        for again in (first["model_call"], last):
            evidence = copy.deepcopy(self.evidence)
            reviewer = AsyncMock(side_effect=[("", first["model_call"]), ("", again)])
            service.reset_mock()
            with patch.object(auto, "sealed", return_value=self.scope), patch.object(audit, "_review", reviewer), \
                    patch.object(auto.repair, "generate", AsyncMock(return_value=call)) as edit, \
                    patch.object(audit, "_load_candidate", side_effect=[(self.payload, {})] * 3 + [(expected, {})] * 2):
                work = auto.review_before_acceptance(
                    evidence, brief, run, lambda value: None, root=self.root,
                    contract_digest=auto.digest(self.scope), service=service,
                )
                if again is last:
                    self.assertEqual(await work, updated)
                else:
                    with self.assertRaisesRegex(RuntimeError, "requires a decision"):
                        await work
                edit.assert_awaited_once()
                self.assertEqual(edit.await_args.args[0], data)
                self.assertEqual(reviewer.await_count, 2)
                self.assertEqual(reviewer.await_args.args[0], expected)
                service.update_chapter_candidate.assert_called_once()
                req = service.update_chapter_candidate.call_args.kwargs["request"]
                self.assertEqual((req.revision_origin, req.expected_revision), ("model_revision", 12))
        record = evidence["planning_review"]
        auto.verify_review(record, self.scope, evidence)
        history = evidence.pop("chapter_repair")
        with self.assertRaisesRegex(RuntimeError, "provenance"):
            auto.verify_review(record, self.scope, evidence)
        evidence["chapter_repair"] = history
        key = "quote_path_corrections"
        if misplaced_quote:
            self.assertEqual(history[key], data[key])
            self.assertEqual(history["initial_review"]["model_call"], first["model_call"])
            for mutate in ("remove", "replace", "omit_authorization"):
                tampered = copy.deepcopy(evidence)
                scope = dict(self.scope)
                if mutate == "remove":
                    del tampered["chapter_repair"][key]
                elif mutate == "replace":
                    tampered["chapter_repair"][key][0]["new_path"] = "chapters.2.candidate.title"
                else:
                    del scope["locate_chapter_quotes"]
                with self.subTest(mutate=mutate), self.assertRaisesRegex(RuntimeError, "history|exact source"):
                    auto.verify_review(record, scope, tampered)
        else:
            self.assertNotIn(key, history)
            with self.assertRaisesRegex(RuntimeError, "history"):
                auto.verify_review(record, self.scope, dict(evidence, chapter_repair={**history, key: None}))
        for key in ("input_sha256", "raw_content_sha256", "provider", "model", "finish_reason"):
            tampered = copy.deepcopy(evidence)
            tampered["chapter_repair"]["model_call"][key] = "other"
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                auto.verify_review(record, self.scope, tampered)
        record["input_payload"]["chapter_candidates"][0]["candidate"]["title"] = "已改动"
        record["input_sha256"] = auto.digest(record["input_payload"])
        with self.assertRaisesRegex(RuntimeError, "differs"):
            auto.verify_review(record, self.scope, evidence)

    async def test_live_review_rereads_candidate_and_stops_on_drift(self):
        changed = {**self.payload, "candidate_revision": 3}
        run = SimpleNamespace(run_id=self.evidence["run_id"], revision=12,
                              coverage=SimpleNamespace(unresolved_count=0, conflict_count=0))
        brief = SimpleNamespace(model_dump=lambda mode: self.brief)
        call = self.record()["model_call"]
        for current in (self.payload, changed):
            reviews = AsyncMock(return_value=(call["raw_content"], call))
            with patch.object(audit, "_review", reviews), patch.object(
                audit, "_load_candidate", side_effect=[(self.payload, {}), (current, {})]
            ):
                pending = dict(self.evidence)
                work = auto.review_before_acceptance(
                    pending, brief, run, lambda value: None, root=self.root, contract_digest=auto.digest(self.scope),
                )
                if current is changed:
                    with self.assertRaisesRegex(RuntimeError, "changed"):
                        await work
                else:
                    await work
                    self.assertFalse(pending["planning_review"]["independent_human_review"])
                reviews.assert_awaited_once()

    async def test_unresolved_never_delegates_confirmation_to_the_model(self):
        self.evidence["validation"]["requires_unresolved_confirmation"] = True
        with patch.object(audit, "_review", AsyncMock()) as reviewer:
            with self.assertRaisesRegex(RuntimeError, "Unresolved"):
                await auto.review_before_acceptance(
                    self.evidence, None, None, None, root=self.root, contract_digest=auto.digest(self.scope),
                )
            reviewer.assert_not_awaited()

    def test_arc_failures_are_scoped_by_coordinate_and_attempt_across_resume(self):
        def failed(revision, error, volume=1):
            return {"volume_number": volume, "arc_number": 2, "candidate_revision": revision, "error": error}

        missing = "Not sent: missing preceding fresh Arc V1/A1."
        self.evidence["arc_batches"] = [
            {"failed_count": 0},  # a pre-upgrade checkpoint
            {"failed_candidates": [failed(1, missing), failed(1, "timing", volume=2)]},
            {"failed_candidates": [failed(2, missing), failed(1, "timing", volume=2)]},
            {"failed_candidates": [failed(3, "timing")]},
        ]
        self.write(self.source, self.evidence)
        saved = auto.load_interrupted_plan(self.source, auto.digest(self.scope))
        for extra, reason in [
            ([failed(3, "changed")], "Conflicting"),
            ([failed(4, "timing")], "Repeated.*V1/A2"),
            ([failed(i, str(i)) for i in range(4, 7)], "exhausted.*V1/A2"),
        ]:
            with self.subTest(extra=extra):
                target = self.root / f"failure-{extra[0]['error']}.json"
                self.write(target, {**saved, "arc_batches": [
                    *saved["arc_batches"], *({"failed_candidates": [f]} for f in extra),
                ]})
                with self.assertRaisesRegex(RuntimeError, reason):
                    auto.load_interrupted_plan(target, auto.digest(self.scope))

    def test_preflight_rejects_corrected_pass_with_earlier_cited_blocker(self):
        self.write(self.source, self.evidence)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        ids = [self.evidence[k] for k in ("run_id", "novel_id", "user_id")]
        error = {"decision": "review_required", "findings": [{
            "severity": "major", "candidate_path": "timeline[0].hidden_truth",
            "candidate_excerpt": "未说明", "issue": "未确定关键因果", "recommendation": "明确原因",
        }], "author_layer_coverage": [{"status": "invalid"}]}
        result = {"candidate": {"timeline": [{"hidden_truth": "缘由未说明"}]},
                  "metadata": {"brief_grounding_review": {"attempts": [
                      {"valid": False, "content": json.dumps(error)},
                      {"valid": True, "content": '{"decision":"pass","findings":[]}'},
                  ]}}}
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,NULL,?,NULL)", (
            *ids, json.dumps(self.brief), json.dumps(result),
        ))
        conn.commit()
        before = db.read_bytes(), self.source.read_bytes()
        with patch.object(auto.subprocess, "run") as child:
            with self.assertRaisesRegex(RuntimeError, "unresolved cited findings"):
                auto._preflight_interrupted_plan(self.source, self.scope)
            child.assert_not_called()
        self.assertEqual(before, (db.read_bytes(), self.source.read_bytes()))

    def test_named_husband_checked_before_resume_and_at_delivery(self):
        self.brief.update(
            style_guide={"structure": "请自行创作叫错小名的缘故，在作者层先确定答案。"},
            additional_requirements=["在作者层落实叫错小名的缘故，小名持有者和亡夫是两个不同的具名人物。"],
        )
        self.scope["brief"].update(self.brief)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief),
                             autobook_contract_sha256=auto.digest(self.scope))
        self.write(self.source, self.evidence)
        bible = {"characters": [{"canonical_name": "谢齐", "role": "亡夫的旧友"}]}
        self.payload["coverage_report"].update(covered_count=1, requirements=[dict(
            requirement_id="REQ-001", source="additional_requirement", status="covered",
            requirement=self.brief["additional_requirements"][0], validation_method="deepseek_grounded",
            evidence_paths=["characters[0].role"], evidence_excerpts=["亡夫的旧友"],
        )])
        self._assert_identity_conflict(bible)

    def test_opening_credit_checked_before_resume_and_at_delivery(self):
        self.brief.update(pov_strategy="第三人称限知，跟随陆沙。", premise="陆沙在幕后，台下只记得她师父的名字。")
        self.scope["brief"].update(self.brief)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief),
                             autobook_contract_sha256=auto.digest(self.scope))
        self.write(self.source, self.evidence)
        self._assert_identity_conflict(dict(
            characters=[dict(canonical_name="陆沙", initial_state="尚未署名。")],
            timeline=[dict(event="旧作展出。", consequence="落款只有陆沙，外界只记得陆沙。")],
        ))

    def test_future_mentor_ending_checked_before_resume_and_at_delivery(self):
        self.brief.update(
            pov_strategy="第三人称限知，跟随陆沙。",
            style_guide={"ending": "交代陆沙的决定，师徒此后如何相处。"},
        )
        self.scope["brief"].update(self.brief)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief),
                             autobook_contract_sha256=auto.digest(self.scope))
        self.write(self.source, self.evidence)
        self._assert_identity_conflict({"characters": [
            {"canonical_name": "陆沙", "relationships": [
                {"target_name": "谢齐", "description": "谢齐是她的师父，教她修船。"}]},
            {"canonical_name": "谢齐", "role": "船长，已故"},
        ]})

    def _assert_identity_conflict(self, bible):
        self.payload["story_bible_candidate"] = bible
        with self.assertRaisesRegex(RuntimeError, "Story Bible identity conflict"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        ids = [self.evidence[k] for k in ("run_id", "novel_id", "user_id")]
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,NULL,?,NULL)", (
            *ids, json.dumps(self.brief), json.dumps({"candidate": bible}),
        ))
        conn.commit()
        before = db.read_bytes(), self.source.read_bytes()
        with patch.object(auto.subprocess, "run") as child:
            with self.assertRaisesRegex(RuntimeError, "Interrupted Story Bible identity conflict"):
                auto._preflight_interrupted_plan(self.source, self.scope)
            child.assert_not_called()
        self.assertEqual(before, (db.read_bytes(), self.source.read_bytes()))

    def test_outline_coverage_keeps_opening_audience_exclusive_during_replay(self):
        report = dict(requirements=[], covered_count=0, unresolved_count=0, conflict_count=0, all_resolved=True)
        brief = dict(pov_strategy="第三人称限知，跟随徐风。", premise="徐风站在幕后，台下只记得她师父的名字。")
        bible = {"characters": [{"canonical_name": name} for name in ("徐风", "陈望", "张师云")]}
        plan = dict(story_premise="幕后七年，台下却只记得师父陈望与旧画师张师云的名字。")
        for review in (False, True):
            with self.assertRaisesRegex(RuntimeError, "开篇观众"):
                auto.require_resolved_outline(report, brief=brief, story_bible=bible, novel_plan=plan,
                                              review_input=review)
        auto.require_resolved_outline(report, brief=brief, story_bible=bible,
                                      novel_plan=dict(story_premise="台下只记得师父陈望的名字。"))

    def test_outline_coverage_replays_chapter_progression_contract(self):
        requirement = "全书预计两章，每章推进一项证据、关系或行动状态。"
        brief = {
            "constraints": [requirement],
            "additional_requirements": [],
            "estimated_chapter_count": 2,
        }
        beats = []
        paths = []
        excerpts = []
        for number, kind in ((1, "evidence"), (2, "relationship")):
            progression = {
                "kind": kind,
                "subject": f"事项{number}的状态",
                "before": f"事项{number}尚未确认",
                "after": f"事项{number}已经确认",
                "cause": f"第{number}次核对得到记录",
            }
            summary = (
                f"核对{progression['subject']}，由{progression['before']}变为"
                f"{progression['after']}，原因是{progression['cause']}。"
            )
            beats.append({
                "target_chapter": number,
                "summary": summary,
                "purpose": "",
                "metadata": {"chapter_progression": progression},
            })
            paths.append(f"novel_plan.main_plot[{number - 1}].metadata.chapter_progression")
            excerpts.append(
                f"第{number}章：{summary}；{kind} 状态变化："
                f"{progression['subject']}，由「{progression['before']}」变为"
                f"「{progression['after']}」；原因：{progression['cause']}"
            )
        row = {
            "requirement_id": "REQ-001",
            "source": "constraint",
            "requirement": requirement,
            "status": "covered",
            "validation_method": "chapter_progression_contract",
            "evidence_paths": paths,
            "evidence_excerpts": excerpts,
        }
        report = {
            "requirements": [row],
            "covered_count": 1,
            "unresolved_count": 0,
            "conflict_count": 0,
            "all_resolved": True,
            "validator_version": "intent_polarity_v6",
        }
        plan = {"main_plot": beats}
        auto.require_resolved_outline(report, brief=brief, story_bible={}, novel_plan=plan)

        invalid = dict(report, requirements=[dict(
            row,
            evidence_excerpts=[excerpts[0], "unmatched citation"],
        )])
        with self.assertRaisesRegex(RuntimeError, "Unmatched chapter progression evidence"):
            auto.require_resolved_outline(invalid, brief=brief, story_bible={}, novel_plan=plan)

        invalid = dict(report, requirements=[dict(
            row,
            evidence_paths=[paths[0], paths[0]],
        )])
        with self.assertRaisesRegex(RuntimeError, "Missing or ambiguous coverage evidence"):
            auto.require_resolved_outline(invalid, brief=brief, story_bible={}, novel_plan=plan)

    def test_outline_coverage_replays_ordered_requirements_and_original_sources(self):
        self.brief.update(constraints=["必须出现车站"], additional_requirements=["必须出现雨伞"])
        self.scope["brief"] = dict(self.brief, expected_project_revision=1)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief),
                             autobook_contract_sha256=auto.digest(self.scope))
        self.write(self.source, self.evidence)
        bible = {"world": {"premise": "两位老朋友在车站\n  见面。"}}
        plan = {"main_plot": [{"summary": "他还了雨伞。"}]}
        rows = [
            dict(requirement_id="REQ-001", source="constraint", requirement="必须出现车站",
                 status="covered", validation_method="intent_phrase",
                 evidence_paths=["story_bible.world.premise"], evidence_excerpts=["两位老朋友在车站 见面。"]),
            dict(requirement_id="REQ-002", source="additional_requirement", requirement="必须出现雨伞",
                 status="covered", validation_method="intent_phrase",
                 evidence_paths=["novel_plan.main_plot[0].summary"], evidence_excerpts=["他还了雨伞。"]),
        ]
        valid = dict(requirements=rows, conflict_count=0, unresolved_count=0, covered_count=2)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,?,?,NULL)", (
            *(self.evidence[k] for k in ("run_id", "novel_id", "user_id")),
            json.dumps(self.brief), json.dumps(dict(candidate=plan)), json.dumps(dict(candidate=bible)),
        ))
        self.payload.update(story_bible_candidate=bible, novel_plan_candidate=plan)

        def apply_coverage(report):
            self.payload["coverage_report"] = report
            conn.execute("UPDATE blueprint_runs SET coverage_json=?", (json.dumps(dict(report, all_resolved=True)),))
            conn.commit()

        apply_coverage(valid)
        self.assertFalse(auto._preflight_interrupted_plan(self.source, self.scope))
        auto.verify_review(self.record(), self.scope, self.evidence)
        for flag in (False, None, 1):
            self.payload["coverage_report"] = dict(valid, all_resolved=flag)
            with self.subTest(flag=flag), self.assertRaisesRegex(RuntimeError, "coverage"):
                auto.verify_review(self.record(), self.scope, self.evidence)
        changes = [
            dict(requirements=[], covered_count=0), dict(requirements=rows[:1], covered_count=1),
            dict(requirements=rows[::-1]), dict(requirements=rows[:1] * 2),
            dict(conflict_count=False), dict(covered_count=2.0),
        ]
        for wrong in (dict(requirement="修改要求"), dict(source="constraint"), dict(requirement_id="REQ-003"),
                      dict(evidence_paths=["novel_plan.main_plot[1].summary"]), dict(evidence_paths=[]),
                      dict(evidence_excerpts=["并非原文"]), dict(evidence_excerpts=[""]),
                      dict(evidence_paths=rows[0]["evidence_paths"], evidence_excerpts=rows[0]["evidence_excerpts"]),
                      dict(evidence_excerpts=["他还了"]),
                      dict(evidence_paths=["novel_plan.main_plot[0].summary", "wrong.path"]),
                      dict(evidence_paths=["story_bible.world.premise"])):
            changes.append(dict(requirements=[rows[0], dict(rows[1], **wrong)]))
        for change in changes:
            apply_coverage(dict(valid, **change))
            initial = db.read_bytes(), self.source.read_bytes()
            for check in (lambda: auto._preflight_interrupted_plan(self.source, self.scope),
                          lambda: auto.verify_review(self.record(), self.scope, self.evidence)):
                with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "coverage"):
                    check()
            self.assertEqual(initial, (db.read_bytes(), self.source.read_bytes()))

    def test_coverage_v3_uses_a_prefix_but_current_validation_cites_the_late_match(self):
        from app.blueprints.service import BlueprintRunService as Service

        text = "雨" * 180 + "车站" + "旁" * 90
        row = dict(requirement_id="REQ-001", source="constraint", requirement="必须出现车站",
                   status="covered", validation_method="intent_phrase", evidence_paths=["story_bible.world.premise"])

        def replay(version, excerpt, source=text):
            report = dict(validator_version=version, requirements=[dict(row, evidence_excerpts=[excerpt])],
                          covered_count=1, unresolved_count=0, conflict_count=0, all_resolved=True)
            auto.require_resolved_outline(report, brief={"constraints": [row["requirement"]]},
                                          story_bible={"world": {"premise": source}}, novel_plan={})

        replay("intent_polarity_v3", text[:240])
        replay("intent_polarity_v5", Service._coverage_excerpt(text, 180))
        with self.assertRaisesRegex(RuntimeError, "coverage"):
            replay("intent_polarity_v5", text[:240])
        with self.assertRaisesRegex(RuntimeError, "coverage"):
            replay("intent_polarity_v3", "雨" * 240, "雨" * 252 + "车站")

    def test_frozen_v5_review_replays_prefix_intent_without_downgrading_new_plans(self):
        requirement = "请在作者层解释台上叫错小名的缘故，不得用误会一笔带过。"
        brief = dict(premise="请自行创作台上叫错小名的缘故，在作者层确定答案。",
                     additional_requirements=[requirement])
        quote = "沈雾记得安宁在河边唱歌。"
        bible = {"timeline": [{"hidden_truth": quote}]}
        row = dict(requirement_id="REQ-001", source="additional_requirement", requirement=requirement,
                   status="covered", validation_method="deepseek_grounded",
                   evidence_paths=["timeline[0].hidden_truth"], evidence_excerpts=[quote],
                   intent="preference", subject="请在作者层解释台上叫错小名的缘故不得用误会一笔带过")
        report = dict(validator_version="intent_polarity_v5", requirements=[row], covered_count=1,
                      unresolved_count=0, conflict_count=0, all_resolved=True)

        def replay(coverage, *, review_input=True):
            auto.require_resolved_outline(coverage, brief=brief, story_bible=bible, novel_plan={},
                                          review_input=review_input)

        replay(report)
        with self.assertRaisesRegex(RuntimeError, "Incorrect coverage intent"):
            replay(report, review_input=False)
        for version in ("intent_polarity_v6", "intent_polarity_v8", "unknown"):
            with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "Incorrect coverage intent"):
                replay(dict(report, validator_version=version))
        for change in (dict(intent="require"), dict(subject="误会"), dict(evidence_excerpts=["虚构引文"])):
            with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "coverage"):
                replay(dict(report, requirements=[dict(row, **change)]))

    def test_private_memory_in_an_arc_stops_replay_despite_a_clean_model_review(self):
        self.brief.update(
            premise="请自行创作台上叫错小名的缘故，在作者层确定答案。",
            additional_requirements=["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        )
        self.scope["brief"] = dict(self.brief, expected_project_revision=1)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief), autobook_contract_sha256=auto.digest(self.scope))
        evidence = "沈雾记得安宁在河边唱歌。"
        self.payload["story_bible_candidate"] = {"timeline": [{"hidden_truth": evidence}]}
        requirement = dict(requirement_id="REQ-001", source="additional_requirement",
                           requirement=self.brief["additional_requirements"][0], status="covered",
                           validation_method="deepseek_grounded", evidence_paths=["timeline[0].hidden_truth"],
                           evidence_excerpts=[evidence])
        self.payload["coverage_report"].update(requirements=[requirement], covered_count=1)
        first = dict(title="第1章：渡口", character_ids=["安宁", "沈雾"],
                     description="安宁认出渡口，灯影里听见亡夫叫了一声“阿鹤”。",
                     consequence="安宁陷入旧忆，沈雾首次听见“阿鹤”。")
        second = dict(title="第2章：喊话", character_ids=["安宁", "沈雾"], description="安宁喊出“阿鹤”。")
        arc = dict(target_chapter_start=1, target_chapter_end=2, turning_points=[first, second])
        self.payload["arc_candidates"] = [dict(candidate=arc)]
        with self.assertRaisesRegex(RuntimeError, "Arc memory conflict.*第1章.*第2章"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        first["consequence"] = "安宁陷入旧忆，沈雾只看见她攥紧了手帕。"
        auto._check_review_outline(self.payload)

    def test_midpoint_replayed_before_resume_and_after_machine_pass(self):
        self.scope.update(finding_schema_version=16)
        self.evidence["autobook_contract_sha256"] = auto.digest(self.scope)
        self.write(self.source, self.evidence)
        plan = {"character_arcs": [{"midpoint_shift": "第1章转身，第2章再会。"}]}
        self.payload["novel_plan_candidate"] = plan
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        ids = [self.evidence[k] for k in ("run_id", "novel_id", "user_id")]
        coverage = dict(self.payload["coverage_report"], covered_count=0, all_resolved=True)
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,?,?,?)", (
            *ids, json.dumps(self.brief), json.dumps(dict(candidate=plan)),
            json.dumps(dict(candidate={"characters": []})), json.dumps(coverage),
        ))
        conn.commit()
        before = db.read_bytes(), self.source.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "midpoint_shift"):
            auto._preflight_interrupted_plan(self.source, self.scope)
        with patch.object(auto, "checked_review", return_value=self.review):
            with self.assertRaisesRegex(RuntimeError, "midpoint_shift"):
                auto.verify_review(self.record(), self.scope, self.evidence)
            auto.verify_review(self.record(), dict(self.scope, finding_schema_version=15), self.evidence)
        self.assertEqual(before, (db.read_bytes(), self.source.read_bytes()))
        plan["character_arcs"][0]["midpoint_shift"] = "第2章：再会。"
        conn.execute("UPDATE blueprint_runs SET novel_plan_result_json=?", (json.dumps(dict(candidate=plan)),))
        conn.commit()
        self.assertFalse(auto._preflight_interrupted_plan(self.source, self.scope))

    def test_volume_event_replayed_before_resume_and_after_machine_pass(self):
        self.write(self.source, self.evidence)
        bible = {"characters": [{"canonical_name": "林雨", "aliases": ["小雨"]}]}
        plan = {
            "main_plot": [{"target_chapter": 2, "character_ids": ["林雨"], "title": "归还蓝伞"}],
            "volume_plans": [
                {"target_word_count": 4000, "major_events": ["小雨归还蓝伞"]},
                {"target_word_count": 4000, "major_events": []},
            ],
        }
        self.payload.update(story_bible_candidate=bible, novel_plan_candidate=plan)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        ids = [self.evidence[k] for k in ("run_id", "novel_id", "user_id")]
        coverage = dict(self.payload["coverage_report"], covered_count=0, all_resolved=True)
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,?,?,?)", (
            *ids, json.dumps(self.brief), json.dumps(dict(candidate=plan)),
            json.dumps(dict(candidate=bible)), json.dumps(coverage),
        ))
        conn.commit()
        before = db.read_bytes(), self.source.read_bytes()
        with self.subTest("review"), self.assertRaisesRegex(RuntimeError, "归还蓝伞.*第2章.*第1卷"):
            auto.verify_review(self.record(), self.scope, self.evidence)
        with patch.object(auto.subprocess, "run") as child:
            with self.assertRaisesRegex(RuntimeError, "归还蓝伞.*第2章.*第1卷"):
                auto.advance(self.root, self.scope)
            child.assert_not_called()
        self.assertEqual(before, (db.read_bytes(), self.source.read_bytes()))
        plan["volume_plans"].reverse()
        conn.execute("UPDATE blueprint_runs SET novel_plan_result_json=?", (json.dumps(dict(candidate=plan)),))
        conn.commit()
        self.assertFalse(auto._preflight_interrupted_plan(self.source, self.scope))
        auto.verify_review(self.record(), self.scope, self.evidence)

    def test_interrupted_outline_rechecks_frozen_source_and_deadline_before_spending(self):
        self.args.resume = True
        self.brief["ending_constraint"] = "租期在展会结束后到期。"
        self.file.write_text(json.dumps(self.brief), encoding="utf-8")
        self.scope["brief"] = {**self.brief, "expected_project_revision": 1}
        self.scope["input_sha256"] = auto.digest(self.file.read_bytes())
        save_edition_evidence(self.root / "authorization.json", dict(self.scope), create_only=False)
        self.evidence.update(source_brief_sha256=auto.digest(self.brief),
                             autobook_contract_sha256=auto.digest(self.scope))
        self.write(self.source, self.evidence)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json)")
        ids = [self.evidence[k] for k in ("run_id", "novel_id", "user_id")]
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,NULL,NULL,NULL)", (*ids, json.dumps(self.brief)))
        conn.commit()
        with patch.object(auto.subprocess, "run") as child:
            self.assertEqual(auto.execute(self.args, self.base)["model_requests"], 0)
            beats = [{"target_chapter": 7, "summary": "租期届满，她交钥匙。"},
                     {"target_chapter": 15, "summary": "展会开始。"}]
            conn.execute("UPDATE blueprint_runs SET novel_plan_result_json=?",
                         (json.dumps({"candidate": {"main_plot": beats}}),))
            conn.commit()
            original = db.read_bytes(), self.source.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "author deadline"):
                auto.execute(self.args, self.base)
            with self.assertRaisesRegex(RuntimeError, "author deadline"):
                auto.advance(self.root, self.scope)
            self.assertEqual(original, (db.read_bytes(), self.source.read_bytes()))
            action = "钟师傅把承诺修好的挂钟交给了学徒。"
            conn.execute("UPDATE blueprint_runs SET story_bible_result_json=?, novel_plan_result_json=?", (
                json.dumps({"candidate": {"timeline": [{"event": "展览日，" + action}]}}),
                json.dumps({"candidate": {"main_plot": [{"summary": "展览日前，" + action}]}}),
            ))
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "date conflict"):
                auto.execute(self.args, self.base)
            conn.execute("UPDATE blueprint_runs SET novel_plan_result_json=?", (json.dumps({"candidate": {}}),))
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "Missing requirement coverage"):
                auto.execute(self.args, self.base)
            coverage = dict(covered_count=0, conflict_count=1, unresolved_count=1, all_resolved=False,
                            requirements=[{"requirement_id": "REQ-001", "status": "unresolved"},
                                          {"requirement_id": "REQ-002", "status": "conflict"}])
            for report in (coverage, dict(coverage, all_resolved=True, covered_count=2, conflict_count=0,
                                          unresolved_count=0)):
                conn.execute("UPDATE blueprint_runs SET coverage_json=?", (json.dumps(report),))
                conn.commit()
                original = db.read_bytes(), self.source.read_bytes()
                for operation in (lambda: auto.execute(self.args, self.base),
                                  lambda: auto.advance(self.root, self.scope)):
                    with self.assertRaisesRegex(RuntimeError, "REQ-001.*REQ-002"):
                        operation()
                self.assertEqual(original, (db.read_bytes(), self.source.read_bytes()))
            ready = dict(covered_count=0, conflict_count=0, unresolved_count=0, all_resolved=True, requirements=[])
            conn.execute("UPDATE blueprint_runs SET coverage_json=?", (json.dumps(ready),))
            conn.commit()
            self.assertEqual(auto.execute(self.args, self.base)["model_requests"], 0)
            child.assert_not_called()
            conn.execute("UPDATE blueprint_runs SET book_brief_json='{}'")
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "frozen source"):
                auto.execute(self.args, self.base)
            child.assert_not_called()

    def test_preflight_checks_only_current_ready_arc_before_paying_for_new_chapters(self):
        line = "船是撑回来了，掌舵的人却换了"
        plan = dict(main_plot=[dict(title=line, target_chapter=5, character_ids=["沈雾"],
                                    summary=f"傍晚沈雾对秦川说“{line}”。")])
        arc = dict(target_chapter_end=4, closing_state=f"秦川听沈雾点出“{line}”。")
        ready = dict(covered_count=0, conflict_count=0, unresolved_count=0, all_resolved=True, requirements=[])
        data = dict(self.evidence, autobook_contract_sha256=auto.digest(self.scope),
                    events=[dict(stage="full_book_compilation", compilation_revision=2)])
        self.write(self.source, data)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json, full_book_compilation_revision)")
        ids = [data[k] for k in ("run_id", "novel_id", "user_id")]
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,?,?,?,2)", (
            *ids, json.dumps(self.brief), json.dumps(dict(candidate=plan)), '{"candidate":{}}', json.dumps(ready)))
        conn.execute("CREATE TABLE blueprint_arc_candidates(run_id,compilation_revision,volume_number,arc_number,"
                     "candidate_revision,status,result_json)")

        def save_arc(run_id, compilation, revision, status, candidate):
            conn.execute("INSERT INTO blueprint_arc_candidates VALUES (?,?,1,1,?,?,?)",
                         (run_id, compilation, revision, status, json.dumps(dict(candidate=candidate))))
            conn.commit()

        save_arc("unrelated", 2, 1, "ready", arc)
        save_arc(ids[0], 1, 1, "ready", arc)
        save_arc(ids[0], 2, 1, "ready", arc)
        with patch.object(auto.subprocess, "run") as child:
            before = db.read_bytes(), self.source.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "Interrupted Arc.*第5章"):
                auto.advance(self.root, self.scope)
            child.assert_not_called()
            self.assertEqual(before, (db.read_bytes(), self.source.read_bytes()))
        save_arc(ids[0], 2, 2, "failed", {})
        self.assertFalse(auto._preflight_interrupted_plan(self.source, self.scope))
        save_arc(ids[0], 2, 3, "ready", dict(arc, closing_state="沈雾还没有开口。"))
        self.assertFalse(auto._preflight_interrupted_plan(self.source, self.scope))
        turn = dict(title=f"第4章：{line}", description=plan["main_plot"][0]["summary"] + "秦川点头。")
        save_arc(ids[0], 2, 4, "ready", dict(target_chapter_end=4, turning_points=[turn]))
        with self.assertRaisesRegex(RuntimeError, "Interrupted Arc.*第5章"):
            auto._preflight_interrupted_plan(self.source, self.scope)
        conn.execute("UPDATE blueprint_runs SET full_book_compilation_revision=3")
        conn.commit()
        with self.assertRaisesRegex(RuntimeError, "compilation revision"):
            auto._preflight_interrupted_plan(self.source, self.scope)

    def test_interrupted_plan_preserves_failure_budget_and_refuses_repeat(self):
        failure = {"chapter_number": 1, "error": "a"}
        batch = {"failed_candidates": [failure]}
        self.evidence["chapter_batches"] = [batch]
        self.write(self.source, self.evidence)
        saved = auto.load_interrupted_plan(self.source, auto.digest(self.scope))
        self.assertEqual(auto.prior_chapter_failures(saved)[0], {1: 1})
        saved["chapter_batches"].append(batch)
        with self.assertRaisesRegex(RuntimeError, "Repeated"):
            auto.prior_chapter_failures(saved)
        with self.assertRaises(RuntimeError):
            auto.load_interrupted_plan(self.source, "0" * 64)
        for name in ("finished_at", "review_started_at", "error"):
            target = self.root / f"{name}.json"
            self.write(target, {**self.evidence, name: "stopped"})
            with self.assertRaises(RuntimeError):
                auto.load_interrupted_plan(target, auto.digest(self.scope))

    def test_ready_outline_coverage_error_requires_read_only_replay_before_resume(self):
        stopped = {
            **self.evidence,
            "accepted_chapters": 0,
            "events": [{"stage": "novel_plan", "status": "ready"}],
            "finished_at": "2026-12-21T00:00:00+00:00",
            "error": {
                "type": "RuntimeError",
                "message": "Missing or ambiguous coverage evidence for REQ-005.",
            },
        }
        self.write(self.source, stopped)
        original = self.source.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "Only an interrupted matching"):
            auto.load_interrupted_plan(self.source, auto.digest(self.scope))
        saved = auto.load_interrupted_plan(
            self.source,
            auto.digest(self.scope),
            allow_coverage_validation_stop=True,
        )
        self.assertEqual(saved["error"]["message"], stopped["error"]["message"])
        self.assertEqual(self.source.read_bytes(), original)

        auto._authorize_coverage_validation_resume(self.source, original)
        resumed = auto.sealed(self.source)
        self.assertNotIn("error", resumed)
        self.assertNotIn("finished_at", resumed)
        event = resumed["events"][-1]
        self.assertEqual(event["stage"], "deterministic_coverage_resume_authorized")
        self.assertEqual(event["prior_error"], stopped["error"]["message"])
        self.assertEqual(event["prior_checkpoint_sha256"], auto.digest(original))

        invalid = {**stopped, "error": {"type": "RuntimeError", "message": "other failure"}}
        target = self.root / "other-ready-error.json"
        self.write(target, invalid)
        with self.assertRaises(RuntimeError):
            auto.load_interrupted_plan(target, auto.digest(self.scope), allow_coverage_validation_stop=True)

    def test_repeated_deepseek_timeout_stop_allows_one_audited_recovery(self):
        from app.config.settings import settings

        plan = copy.deepcopy(self.evidence)
        plan.update(
            finished_at="2026-12-14T07:36:52+00:00",
            error={
                "type": "RuntimeError",
                "message": (
                    "Chapter generation stopped after a repeated or exhausted "
                    "per-chapter failure; original candidates and errors were preserved."
                ),
            },
            chapter_batches=[
                {"failed_candidates": [{"chapter_number": 16, "error": "Request timed out."}]},
                {"failed_candidates": [
                    {"chapter_number": 16, "error": "Request timed out."},
                    {"chapter_number": 17, "error": (
                        "Chapter generation requires all preceding fresh candidates; "
                        "missing chapter 16. Retry that chapter first."
                    )},
                ]},
            ],
        )
        plan["events"].append({
            "stage": "chapter_generation_stopped_repeated_failure",
            "failures": [{"chapter_number": 16, "attempt_count": 2, "error": "Request timed out."}],
        })
        self.write(self.source, plan)

        with patch.object(settings, "deepseek_request_timeout_seconds", 600.0):
            recovered = auto.load_interrupted_plan(self.source, auto.digest(self.scope))

        self.assertNotIn("finished_at", recovered)
        self.assertNotIn("error", recovered)
        self.assertEqual(auto.prior_chapter_failures(recovered), ({}, {}))
        self.assertEqual(
            [event["stage"] for event in recovered["events"] if "timeout_recovery" in event["stage"]],
            ["chapter_timeout_recovery_authorized"],
        )
        self.assertEqual(recovered["chapter_batches"], plan["chapter_batches"])
        self.assertIn("finished_at", auto.sealed(self.source))

        repeated = copy.deepcopy(plan)
        repeated["events"].append({"stage": "chapter_timeout_recovery_authorized"})
        target = self.root / "second-timeout-recovery.json"
        self.write(target, repeated)
        with patch.object(settings, "deepseek_request_timeout_seconds", 600.0):
            with self.assertRaisesRegex(RuntimeError, "interrupted matching pre-review"):
                auto.load_interrupted_plan(target, auto.digest(self.scope))

        rejected = copy.deepcopy(plan)
        rejected["chapter_batches"][0]["failed_candidates"][0]["error"] = "invalid JSON"
        target = self.root / "non-timeout-stop.json"
        self.write(target, rejected)
        with patch.object(settings, "deepseek_request_timeout_seconds", 600.0):
            with self.assertRaisesRegex(RuntimeError, "interrupted matching pre-review"):
                auto.load_interrupted_plan(target, auto.digest(self.scope))

    def balance_stop(self):
        plan = copy.deepcopy(self.evidence)
        plan.update(
            finished_at="2026-12-14T13:22:07+00:00",
            error={
                "type": "RuntimeError",
                "message": "Chapter generation stopped: provider_insufficient_balance (HTTP 402)",
            },
            chapter_batches=[{
                "attempt": 1,
                "revision": 12,
                "provider_insufficient_balance": True,
                "failed_candidates": [{
                    "chapter_number": 5,
                    "candidate_revision": 1,
                    "error": (
                        "Error code: 402 - {'error': {'message': 'Insufficient Balance', "
                        "'type': 'insufficient_balance_error'}}"
                    ),
                }],
            }],
        )
        return plan

    def test_provider_balance_stop_requires_explicit_hash_bound_recovery(self):
        plan = self.balance_stop()
        self.write(self.source, plan)
        parent_sha256 = auto.digest(self.source.read_bytes())

        with self.assertRaisesRegex(RuntimeError, "explicit balance recovery"):
            auto.load_interrupted_plan(self.source, auto.digest(self.scope))
        with self.assertRaisesRegex(RuntimeError, "exact unchanged pre-review HTTP 402"):
            auto.load_interrupted_plan(
                self.source,
                auto.digest(self.scope),
                balance_recovery_parent_sha256="0" * 64,
            )

        recovered = auto.load_interrupted_plan(
            self.source,
            auto.digest(self.scope),
            balance_recovery_parent_sha256=parent_sha256,
        )
        self.assertNotIn("error", recovered)
        self.assertNotIn("finished_at", recovered)
        self.assertEqual(auto.prior_chapter_failures(recovered)[0], {5: 1})
        recovery = [
            event for event in recovered["events"]
            if event["stage"] == "provider_balance_recovery_authorized"
        ]
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0]["checkpoint_sha256"], parent_sha256)
        self.assertEqual(recovery[0]["preserved_failed_candidates"], plan["chapter_batches"][0]["failed_candidates"])
        self.assertFalse(recovery[0]["automatic_retry"])
        self.assertEqual(auto.sealed(self.source), plan)

        second = copy.deepcopy(plan)
        second["events"].append({"stage": "provider_balance_recovery_authorized"})
        target = self.root / "second-balance-stop.json"
        self.write(target, second)
        with self.assertRaisesRegex(RuntimeError, "exact unchanged pre-review HTTP 402"):
            auto.load_interrupted_plan(
                target,
                auto.digest(self.scope),
                balance_recovery_parent_sha256=auto.digest(target.read_bytes()),
            )

    @patch.object(audit, "_load_candidate")
    def test_replay_marks_an_authorized_402_resume_as_recovered(self, load):
        load.return_value = self.payload, {}
        self.storage()
        self.write(self.source, self.balance_stop())
        recovered = auto.load_interrupted_plan(
            self.source, auto.digest(self.scope),
            balance_recovery_parent_sha256=auto.digest(self.source.read_bytes()),
        )
        plan = dict(self.accepted(), events=recovered["events"], chapter_batches=recovered["chapter_batches"])
        save_edition_evidence(self.source, plan, create_only=False)
        run = self.checkpoint()
        run["blueprint_source"].update(evidence_path=str(self.source), brief_sha256=plan["source_brief_sha256"])
        run["run_binding"].update(blueprint_evidence_sha256=run["blueprint_source"]["evidence_sha256"],
                                  blueprint_run_id=plan["run_id"], blueprint_revision=17,
                                  storage_paths={"NOVELFORGE_BLUEPRINT_DB_PATH": str(self.root / self.db)})
        auth = dict(authorization_id="book-1", authorization_revision=1, authorization_expires_at=self.expiry)
        run.update(novel_id=plan["novel_id"], user_id=plan["user_id"], production_authorization=auth,
                   workflow=dict(**auth, effective_model=self.model))
        self.assertEqual(auto.verify_autobook_origin(self.root, run), "automatic_recovered")

    def test_balance_recovery_survives_an_interruption_only_with_one_intact_parent(self):
        plan = self.balance_stop()
        plan["chapter_batches"][0]["failed_candidates"].append({
            "chapter_number": 6, "candidate_revision": 1,
            "error": "Not sent: provider_insufficient_balance earlier in this batch.",
        })
        self.write(self.source, plan)
        raw = self.source.read_bytes()
        saved = auto.load_interrupted_plan(
            self.source, auto.digest(self.scope), balance_recovery_parent_sha256=auto.digest(raw),
        )
        self.assertEqual(saved["events"][0]["original_checkpoint"].encode(), raw)
        self.assertEqual(auto.prior_chapter_failures(saved)[0], {5: 1})
        saved["events"].append({"stage": "resume_existing"})
        saved["chapter_batches"].append({"attempt": 2, "failed_candidates": []})
        save_edition_evidence(self.source, dict(saved), create_only=False)
        self.assertEqual(auto.load_interrupted_plan(self.source, auto.digest(self.scope)), saved)
        for index, mutate in enumerate((
            lambda p: p["events"][0].update(original_checkpoint="{}"),
            lambda p: p["events"][0].update(automatic_retry=True),
            lambda p: p["events"].append(p["events"][0]),
            lambda p: p["chapter_batches"][0].update(revision=13),
            lambda p: p["chapter_batches"][1].update(provider_insufficient_balance=True),
            lambda p: p.update(run_id="another-run"),
            lambda p: p["events"].pop(0),
        )):
            bad = copy.deepcopy(saved)
            mutate(bad)
            target = self.root / f"invalid-recovery-{index}.json"
            self.write(target, bad)
            with self.subTest(index=index), self.assertRaisesRegex(RuntimeError, "402"):
                auto.load_interrupted_plan(target, auto.digest(self.scope))

    def test_balance_probe_rejects_uncertain_responses_without_exposing_provider_details(self):
        import httpx

        settings = SimpleNamespace(deepseek_base_url="https://api.deepseek.com/v1/", deepseek_api_key="test")
        with patch("app.config.settings.get_settings", return_value=settings), patch("httpx.get") as get:
            request = httpx.Request("GET", "https://api.deepseek.com/user/balance")
            for code, raw in ((200, '{"is_available":false}'), (200, '{"is_available":"true"}'),
                              (200, '{"is_available":true,"is_available":false}'), (200, '[]'),
                              (403, 'private'), (302, 'private'), (200, 'private')):
                get.return_value = httpx.Response(code, request=request, text=raw)
                with self.subTest(raw=raw), self.assertRaisesRegex(RuntimeError, "preserved") as exc:
                    auto._check_deepseek_balance()
                self.assertNotIn("private", str(exc.exception))
            get.side_effect = httpx.ConnectTimeout("private")
            with self.assertRaisesRegex(RuntimeError, "preserved"):
                auto._check_deepseek_balance()
            get.side_effect = None
            get.reset_mock()
            get.return_value = httpx.Response(200, request=request, json={"is_available": True})
            auto._check_deepseek_balance()
            get.assert_called_once_with(str(request.url), headers={"Authorization": "Bearer test"},
                                        timeout=15, follow_redirects=False)
            settings.deepseek_base_url = "https://gateway.invalid"
            auto._check_deepseek_balance()
            self.assertEqual(get.call_count, 1)

    def test_balance_recovery_checks_sqlite_before_query_and_balance_before_launch(self):
        plan = self.balance_stop()
        self.write(self.source, plan)
        raw = self.source.read_bytes()
        args = dict(balance_recovery_parent_sha256=auto.digest(raw))
        self.args.resume = self.args.recover_insufficient_balance = True
        self.args.expected_blueprint_sha256 = auto.digest(raw)
        db = self.root / self.db
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE blueprint_runs(run_id, novel_id, user_id, book_brief_json, "
                     "novel_plan_result_json, story_bible_result_json, coverage_json, revision, status, "
                     "full_book_compilation_revision, operation_id, accepted_at, request_json)")
        conn.execute("INSERT INTO blueprint_runs VALUES (?,?,?,?,NULL,NULL,NULL,12,'ready',1,NULL,NULL,?)",
                     (plan["run_id"], plan["novel_id"], plan["user_id"], json.dumps(self.brief),
                      json.dumps({"provider": "deepseek"})))
        conn.execute("CREATE TABLE blueprint_chapter_candidates(run_id, compilation_revision, chapter_number, "
                     "candidate_revision, status, error)")
        error = plan["chapter_batches"][0]["failed_candidates"][0]["error"]
        conn.execute("INSERT INTO blueprint_chapter_candidates VALUES (?,1,5,1,'failed',?)", (plan["run_id"], error))
        conn.commit()
        with patch.object(auto, "_check_deepseek_balance") as check, patch.object(auto.subprocess, "run") as child:
            before = db.read_bytes()
            self.assertEqual(auto.execute(self.args, self.base)["model_requests"], 0)
            check.assert_not_called()
            check.side_effect = RuntimeError("insufficient balance")
            with self.assertRaisesRegex(RuntimeError, "insufficient balance"):
                auto.advance(self.root, self.scope, **args)
            check.assert_called_once()
            child.assert_not_called()
            self.assertEqual((raw, before), (self.source.read_bytes(), db.read_bytes()))
            check.side_effect = None
            child.side_effect = RuntimeError("mock child")
            with self.assertRaisesRegex(RuntimeError, "mock child"):
                auto.advance(self.root, self.scope, **args)
            child.assert_called_once()
            self.assertEqual(child.call_args.kwargs["env"]["R8_BALANCE_RECOVERY_PARENT_SHA256"], auto.digest(raw))
            conn.execute("UPDATE blueprint_chapter_candidates SET candidate_revision=2")
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "candidate history changed"):
                auto.advance(self.root, self.scope, **args)
            conn.execute("UPDATE blueprint_runs SET revision=13")
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "run or model changed"):
                auto.execute(self.args, self.base)
            self.assertEqual(check.call_count, 2)
            child.assert_called_once()

    def test_balance_flags_cannot_start_an_accepted_book(self):
        self.storage()
        self.write(self.source, self.accepted())
        self.args.resume = self.args.recover_insufficient_balance = True
        self.args.expected_blueprint_sha256 = auto.digest(self.source.read_bytes())
        with patch.object(auto.subprocess, "run") as child:
            for preflight in (True, False):
                self.args.preflight_only = preflight
                with self.assertRaisesRegex(RuntimeError, "stopped planning checkpoint"):
                    auto.execute(self.args, self.base)
            with self.assertRaisesRegex(RuntimeError, "stopped planning checkpoint"):
                auto.advance(self.root, self.scope, balance_recovery_parent_sha256=self.args.expected_blueprint_sha256)
            child.assert_not_called()

    def test_provider_balance_recovery_rejects_reviewed_or_non_402_stops(self):
        plan = copy.deepcopy(self.evidence)
        plan.update(
            finished_at="2026-12-14T13:22:07+00:00",
            error={
                "type": "RuntimeError",
                "message": "Chapter generation stopped: provider_insufficient_balance (HTTP 402)",
            },
            chapter_batches=[{
                "provider_insufficient_balance": True,
                "failed_candidates": [{
                    "chapter_number": 5,
                    "candidate_revision": 1,
                    "error": "HTTP 500 provider error",
                }],
            }],
        )
        for label, mutation in (
            ("non-402", lambda value: None),
            ("reviewed", lambda value: value.update(planning_review={"status": "pass"})),
        ):
            current = copy.deepcopy(plan)
            mutation(current)
            target = self.root / f"{label}-balance-stop.json"
            self.write(target, current)
            with self.assertRaisesRegex(RuntimeError, "exact unchanged pre-review HTTP 402"):
                auto.load_interrupted_plan(
                    target,
                    auto.digest(self.scope),
                    balance_recovery_parent_sha256=auto.digest(target.read_bytes()),
                )

    def test_finished_timestamp_requires_complete_full_book_acceptance(self):
        accepted = self.accepted()
        accepted["validation"] = {"acceptance_allowed": True}
        self.assertTrue(auto._full_book_accepted(accepted))
        for incomplete in (
            dict(accepted, error={"message": "failed"}),
            dict(accepted, validation={"acceptance_allowed": False}),
            dict(accepted, full_book_acceptance={"status": "skipped_for_audit"}),
        ):
            with self.subTest(incomplete=incomplete):
                self.assertFalse(auto._full_book_accepted(incomplete))

    def test_replay_requires_one_timely_auto_acceptance_for_each_frozen_version(self):
        from app.orchestrator.storage import NovelOrchestrationStorage
        from app.release_engineering.edition_quality import _verify_auto_acceptances

        start = "2025-01-01T12:00:00+00:00"
        end = "2025-01-02T12:00:00+00:00"
        auth = dict(authorization_id="approval", authorization_revision=1, authorization_expires_at=end)
        policy = dict(**auth, production_mode="authorized_auto")
        scope = dict(production_mode="authorized_auto", idempotency_key="r8-auto-test", blueprint_evidence_sha256="h")
        scores = {"overall": 88}
        chapter = SimpleNamespace(chapter_number=1, chapter_plan_id="plan", chapter_plan_revision=1,
                                  arc_id="arc", arc_revision=1, manuscript_chapter_id="m",
                                  manuscript_revision=4, source_workflow_run_id="w")
        item = dict(**auth, sequence_no=1, candidate_revision=4, authorization_accepted_revision=4,
                    story_state_projection_status="no_change", fact_projection_status="completed")
        run = dict(novel_id="n", user_id="u", orchestration_id="o", orchestration_terminal={"revision": 3},
                   idempotency_key="r8-auto-test", production_authorization=dict(**auth, issued_at=start, scope=scope),
                   blueprint_source={"evidence_sha256": "h"}, accepted_chapters=[item])
        event = dict(**auth, accepted_revision=4, acceptance_mode="authorized_auto",
                     chapter_plan_id="plan", chapter_plan_revision=1, story_arc_id="arc", story_arc_revision=1,
                     quality_vector=scores, quality_overall=88)
        storage = NovelOrchestrationStorage(str(self.root / "test.db"))
        with storage._connect() as db:
            db.execute("""INSERT INTO novel_orchestrations (
                orchestration_id, novel_id, user_id, status, revision, total_chapters, accepted_chapters,
                workflow_policy_json, queue_policy_json, idempotency_key, created_at, updated_at)
                VALUES ('o','n','u','completed',3,1,1,?,'{}','r8-auto-test',?,?)""", (json.dumps(policy), start, start))
            db.execute("""INSERT INTO novel_orchestration_steps VALUES
                ('o',1,'plan',1,1,'title','arc',1,'accepted','w',1,'m',4,4,NULL,?,?)""", (start, start))
            db.execute("""INSERT INTO novel_orchestration_events VALUES
                ('e','o',1,'chapter_auto_accepted',1,?,?)""", (json.dumps(event), start))

            def replay():
                return _verify_auto_acceptances(db, SimpleNamespace(chapters=[chapter]), run,
                                                [scores], auto._unique_fields)

            self.assertEqual(replay(), 1)  # Expired now, valid at the recorded acceptance.
            for sql, values in (
                ("UPDATE novel_orchestration_events SET created_at=?", (end,)),
                ("UPDATE novel_orchestration_events SET payload_json=?", (json.dumps(dict(event, quality_overall=90)),)),
                ("UPDATE novel_orchestration_steps SET workflow_run_id='other'", ()),
                ("DELETE FROM novel_orchestration_events", ()),
                ("INSERT INTO novel_orchestration_events VALUES ('extra','o',2,'chapter_auto_accepted',1,?,?)",
                 (json.dumps(event), start)),
            ):
                with self.subTest(sql=sql):
                    db.execute("SAVEPOINT changed")
                    db.execute(sql, values)
                    with self.assertRaises((ValueError, RuntimeError)):
                        replay()
                    db.execute("ROLLBACK TO changed")
                    db.execute("RELEASE changed")

    def test_author_design_resume_preserves_frozen_versions_and_rejects_unknown_versions(self):
        self.source.touch()
        (self.root / self.db).touch()
        scope = dict(self.scope, author_design_version=design.VERSION, volume_retry_policy="first_outline_alignment_v1")
        scope.pop("blueprint_db_name")
        for version in (*design.SUPPORTED_VERSIONS, True, 0, design.VERSION+1):
            saved = dict(self.scope, author_design_version=version)
            save_edition_evidence(self.root / "authorization.json", dict(saved), create_only=False)
            with self.subTest(version=version):
                if type(version) is int and version in design.SUPPORTED_VERSIONS:
                    self.assertEqual(auto.resume_scope(self.root, dict(scope)), saved)
                else:
                    with self.assertRaisesRegex(RuntimeError, "author design version"):
                        auto.resume_scope(self.root, dict(scope))
        saved = dict(scope, blueprint_db_name=self.db)
        save_edition_evidence(self.root / "authorization.json", dict(saved), create_only=False)
        self.assertEqual(auto.resume_scope(self.root, dict(scope)), saved)
        with self.assertRaisesRegex(RuntimeError, "exact original scope"):
            auto.resume_scope(self.root, dict(scope, volume_retry_policy="other"))

    def test_status_summarizes_design_history_even_before_a_bible_is_saved(self):
        scope = {**self.scope, "author_design_version": 4}
        save_edition_evidence(self.root / "authorization.json", dict(scope), create_only=False)
        self.write(self.source, {
            "autobook_contract_sha256": auto.digest(scope), "events": [],
            "author_design_calls": [
                {"finish_reason": "stop", "content": "作者层私密答案"},
                {"finish_reason": "length", "latency_ms": 714.6},
            ],
        })
        result = inspect_book(self.root, data_parent=self.base)
        self.assertEqual(result["model_requests"], 0)
        self.assertEqual(result["author_design_generation"], {
            "recorded_attempts": 2, "truncated_attempts": 1, "truncated_latency_ms": 715,
        })
        self.assertNotIn("作者层私密答案", str(result))
        self.assertNotIn("story_bible_generation", result)
        self.assertNotIn("novel_plan_generation", result)

    def test_status_counts_only_verified_checkpoint_text_without_whitespace(self):
        from scripts.r8_autobook_status import _accepted_word_count

        db = self.root / "novels.db"
        run = {"novel_id": "n", "accepted_chapters": [],
               "run_binding": {"storage_paths": {"NOVELFORGE_NOVEL_DB_PATH": str(db)}}}
        self.assertEqual(_accepted_word_count(self.root, run), 0)
        content = "  山\t风\r\n灯\u3000影。  "
        sha = auto.digest(content.encode())
        item = dict(chapter_number=1, manuscript_chapter_id="m", accepted_revision=2,
                    workflow_run_id="w", content_sha256=sha, content_characters=len(content))
        run["accepted_chapters"] = [item]
        conn = sqlite3.connect(db)
        try:
            conn.executescript("""
                CREATE TABLE manuscript_chapters (novel_id, chapter_number, manuscript_chapter_id, accepted_revision);
                CREATE TABLE manuscript_revisions (novel_id, manuscript_chapter_id, revision,
                                                   source_workflow_run_id, content_hash, content);
                INSERT INTO manuscript_chapters VALUES ('n',1,'m',2), ('n',2,'next',1), ('other',1,'x',1);
                INSERT INTO manuscript_revisions VALUES ('n','m',1,'old','old','旧稿'),
                    ('n','m',3,'new','new','未接受的稿件'), ('n','next',1,'next','next','下一检查点'),
                    ('other','x',1,'x','x','其他书');
            """)
            conn.execute("INSERT INTO manuscript_revisions VALUES ('n','m',2,'w',?,?)", (sha, content))
            conn.commit()
            before = db.read_bytes()
            self.assertEqual(_accepted_word_count(self.root, run), 5)
            self.assertEqual(before, db.read_bytes())
            for field, value in (("chapter_number", 2), ("workflow_run_id", "old"),
                                 ("accepted_revision", 1), ("content_sha256", "a" * 64)):
                with self.subTest(field=field), self.assertRaises(RuntimeError):
                    _accepted_word_count(self.root, dict(run, accepted_chapters=[dict(item, **{field: value})]))
            conn.execute("UPDATE manuscript_revisions SET content=? WHERE revision=2", (content.replace("风", "雨"),))
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "source or content"):
                _accepted_word_count(self.root, run)
            conn.execute("UPDATE manuscript_chapters SET accepted_revision=NULL")
            conn.commit()
            with self.assertRaisesRegex(RuntimeError, "Missing"):
                _accepted_word_count(self.root, run)
        finally:
            conn.close()

    def _recovered_status_pair(self):
        self.write(self.source, dict(autobook_contract_sha256=auto.digest(self.scope), events=[], finished_at="1"))
        sources = {"runner": "a" * 64}
        binding = dict(runner_sources=sources, novel_id="n")
        parent = dict(self.checkpoint(), started_at="1", result="blocked", finished_at="2",
                      checkpoint_status="terminal_blocked", terminal_error="projection",
                      orchestration_id="o", orchestration_terminal={"revision": 3},
                      novel_id="n", user_id="u", production_authorization={"authorization_id": "book-1"},
                      workflow={"effective_model": self.model}, run_binding=binding,
                      run_binding_sha256=auto.digest(binding), events=[{"stage": "stopped", "at": "2"}])
        self.write(self.output, parent)
        sha = auto.digest(self.output.read_bytes())
        output = self.root / "evidence" / f"edition_recovered_{sha}.json"
        recovery = dict(parent_sha256=sha, parent_path=str(self.output), model_calls=0,
                        expected_orchestration_revision=3, previous_recovery=None,
                        runner_sources_before=sources, runner_sources_after=sources,
                        parent_accepted_chapters=[], parent_chapter_runs=[],
                        parent_terminal={k: parent[k] for k in ("result", "finished_at", "terminal_error",
                                                             "checkpoint_status", "orchestration_terminal")})
        event = dict(stage="terminal_state_recovery_prepared", at="3", parent_sha256=sha,
                     model_calls=0, orchestration_revision=3, accepted_chapters=1)
        child = dict(parent, checkpoint_status="running", finished_at=None, terminal_error=None, result=None,
                     orchestration_terminal=None, state_recovery=recovery, events=[*parent["events"], event],
                     accepted_chapters=[{"chapter_number": 1}], chapter_runs=[{"workflow_run_id": "w"}])
        return output, child

    def test_status_follows_verified_recovery_and_uses_its_file_for_delivery(self):
        output, child = self._recovered_status_pair()
        original = self.output.read_bytes()
        with patch("scripts.r8_autobook_status.verify_autobook_origin", return_value="automatic"), patch(
            "scripts.r8_autobook_status._accepted_word_count", return_value=4050,
        ), patch("scripts.r8_autobook_status._live_orchestration", return_value={"current_sequence_no": 2}):
            self.write(output.with_name("edition_recovered_" + "f"*64 + ".json"), child)
            self.assertEqual(inspect_book(self.root, data_parent=self.base)["stage"], "terminal_blocked")
            self.write(output, child)
            result = inspect_book(self.root, data_parent=self.base)
            self.assertEqual(result["stage"], "running")
            self.assertNotIn("error", result)
            self.assertEqual(result["accepted_chapters"], 1)
            self.assertEqual(result["accepted_word_count"], 4050)
            self.assertEqual(result["current_sequence_no"], 2)
            self.assertEqual(result["recovery_depth"], 1)
            self.assertEqual(result["edition_checkpoint"], "evidence/" + output.name)
            self.assertEqual(result["model_requests"], 0)
            save_edition_evidence(output, dict(child, checkpoint_status="completed", result="pass"), create_only=False)
            with patch("scripts.r8_autobook_status._verified_delivery", return_value={"word_count": 4050}) as verify:
                inspect_book(self.root, data_parent=self.base)
                self.assertEqual(verify.call_args.kwargs["checkpoint"], output)
        self.assertEqual(self.output.read_bytes(), original)

    def test_status_rejects_resealed_foreign_or_inconsistent_recovery(self):
        output, child = self._recovered_status_pair()
        rec = child["state_recovery"]
        binding = dict(child["run_binding"], novel_id="other")
        cases = [dict(state_recovery=dict(rec, **delta)) for delta in (
            dict(parent_sha256="f"*64), dict(parent_path="elsewhere"), dict(parent_chapter_runs=[{}]),
            dict(previous_recovery={}), dict(parent_terminal={}), dict(runner_sources_before={}),
            dict(expected_orchestration_revision=4), dict(model_calls=1),
        )]
        cases += [dict(events=child["events"][:-1]), dict(production_authorization={}), dict(orchestration_id="x"),
                  dict(run_binding=binding, run_binding_sha256=auto.digest(binding))]
        with patch("scripts.r8_autobook_status.verify_autobook_origin", return_value="automatic"):
            for delta in cases:
                save_edition_evidence(output, dict(child, **delta), create_only=False)
                with self.subTest(delta=delta), self.assertRaisesRegex(RuntimeError, "recovery"):
                    inspect_book(self.root, data_parent=self.base)

    def test_status_observes_pause_without_rewriting_the_running_checkpoint(self):
        from scripts.r8_autobook_status import _live_orchestration

        self.write(self.source, self.accepted())
        db = self.root / "workflow_runs.db"
        run = dict(self.checkpoint(), orchestration_id="book", novel_id="n", user_id="owner",
                   run_binding={"storage_paths": {"NOVELFORGE_WORKFLOW_DB_PATH": str(db)}})
        conn = sqlite3.connect(db)
        try:
            conn.execute("CREATE TABLE novel_orchestrations(orchestration_id, novel_id, user_id, "
                         "idempotency_key, status, revision, current_sequence_no, updated_at)")
            conn.execute("INSERT INTO novel_orchestrations VALUES ('book','n','owner',?,'paused',6,2,'now')",
                         (run["idempotency_key"],))
            conn.commit()
            before = db.read_bytes()
            report = _live_orchestration(self.root, run)
            self.assertEqual(report["stage"], "paused")
            self.assertEqual(report["checkpoint_status"], "running")
            self.assertEqual(report["orchestration_revision"], 6)
            self.assertEqual(report["current_sequence_no"], 2)
            self.assertNotIn("accepted_chapters", report)
            for field in ("orchestration_id", "novel_id", "user_id", "idempotency_key"):
                with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "mismatched"):
                    _live_orchestration(self.root, {**run, field: "other"})
            self.assertEqual({}, _live_orchestration(self.root, dict(run, checkpoint_status="completed")))
            self.assertEqual(before, db.read_bytes())
            conn.execute("UPDATE novel_orchestrations SET status='completed'")
            conn.commit()
            self.assertNotIn("stage", _live_orchestration(self.root, run))
        finally:
            conn.close()

    def test_status_separates_confirmed_empty_stops_from_truncation_and_unmeasured_outputs(self):
        from scripts.r8_autobook_status import _generation_counts

        empty = dict(finish_reason="stop", output_sha256=auto.digest(b""), latency_ms=681140.93,
                     usage={"completion_tokens": 7577}, error="Private planner error")
        result = _generation_counts([
            empty, dict(empty, finish_reason="length", latency_ms=77),
            dict(empty, output_sha256=auto.digest(b" ")), {"finish_reason": "stop"},
            dict(empty, latency_ms=8.75, usage={"completion_tokens": 88}),
        ])
        self.assertEqual(result, {
            "recorded_attempts": 5, "truncated_attempts": 1, "truncated_latency_ms": 77,
            "empty_stop_attempts": 2, "empty_stop_latency_ms": 681150, "empty_stop_completion_tokens": 7665,
        })
        for missing in (None, -1, True, float("nan")):
            partial = _generation_counts([empty, dict(empty, latency_ms=missing, usage={"completion_tokens": missing})])
            self.assertIsNone(partial["empty_stop_latency_ms"])
            self.assertIsNone(partial["empty_stop_completion_tokens"])
        self.assertIsNone(_generation_counts([dict(empty, usage=None)])["empty_stop_completion_tokens"])
        self.assertNotIn("empty_stop_attempts", _generation_counts([dict(empty, finish_reason="length")]))

    def test_status_reads_only_current_heads_and_never_counts_plans_as_accepted_prose(self):
        self.assertEqual(inspect_book(self.root, data_parent=self.base)["stage"], "initializing")
        database = self.root / self.db
        conn = sqlite3.connect(database)
        try:
            conn.executescript("""
                CREATE TABLE blueprint_runs(run_id, status, revision, full_book_compilation_revision, updated_at);
                CREATE TABLE blueprint_arc_candidates(run_id, compilation_revision, volume_number, arc_number,
                                                       candidate_revision, status, updated_at);
                CREATE TABLE blueprint_chapter_candidates(run_id, compilation_revision, chapter_number,
                                                           candidate_revision, status, updated_at);
                INSERT INTO blueprint_runs VALUES ('run', 'building_chapter_candidates', 7, 2, '1');
                INSERT INTO blueprint_arc_candidates VALUES ('run', 2, 1, 1, 1, 'ready', '2');
                INSERT INTO blueprint_chapter_candidates VALUES ('run', 1, 4, 1, 'ready', '3');
                INSERT INTO blueprint_chapter_candidates VALUES ('other', 2, 3, 1, 'ready', '4');
                INSERT INTO blueprint_chapter_candidates VALUES ('run', 2, 1, 1, 'ready', '5');
                INSERT INTO blueprint_chapter_candidates VALUES ('run', 2, 2, 1, 'ready', '6');
                INSERT INTO blueprint_chapter_candidates VALUES ('run', 2, 2, 2, 'failed', '7');
                ALTER TABLE blueprint_arc_candidates ADD COLUMN result_json TEXT;
                ALTER TABLE blueprint_chapter_candidates ADD COLUMN result_json TEXT;
                ALTER TABLE blueprint_runs ADD COLUMN novel_plan_result_json TEXT;
                ALTER TABLE blueprint_runs ADD COLUMN story_bible_result_json TEXT;
            """)
            # Older revisions, unrelated books and earlier compilations must not
            # inflate the cost reported for the current candidates.
            history = [{"finish_reason": "length", "latency_ms": 320.7, "error": "私有内容"},
                       {"finish_reason": "stop", "latency_ms": 90}]
            conn.execute("UPDATE blueprint_runs SET novel_plan_result_json=?, story_bible_result_json=?", (
                json.dumps({"metadata": {"planner_generation_history": history}}),
                json.dumps({"metadata": {"generation_attempts": 3, "first_finish_reason": "length",
                                          "brief_grounding_review": {"attempts": [{"content": "私有内容"}]}}}),
            ))
            conn.execute("UPDATE blueprint_chapter_candidates SET result_json=? WHERE status='ready'",
                         (json.dumps({"metadata": {"planner_generation_history": history}}),))
            conn.execute("UPDATE blueprint_arc_candidates SET result_json=?", (json.dumps({
                "metadata": {"planner_generation_history": [{"finish_reason": "length"}]},
            }),))
            conn.commit()
        finally:
            conn.close()
        self.evidence.update(run_id="run", events=[
            {"stage": "full_book_compilation", "arc_count": 1, "chapter_count": 2},
        ])
        self.write(self.source, self.evidence)
        before = database.read_bytes()
        result = inspect_book(self.root, data_parent=self.base)
        self.assertEqual(result["arc_candidates"], {"ready": 1})
        self.assertNotIn("author_design_generation", result)
        self.assertEqual(result["novel_plan_generation"], {
            "recorded_attempts": 2, "truncated_attempts": 1, "truncated_latency_ms": 321,
        })
        self.assertEqual(result["story_bible_generation"], {
            "recorded_attempts": 3, "first_truncated": True, "grounding_review_attempts": 1,
        })
        self.assertEqual(result["chapter_candidates"], {"ready": 1, "failed": 1})
        self.assertEqual(result["chapter_generation"], {
            "recorded_attempts": 2, "truncated_attempts": 1, "truncated_latency_ms": 321,
        })
        self.assertEqual(result["arc_generation"], {
            "recorded_attempts": 1, "truncated_attempts": 1, "truncated_latency_ms": None,
        })
        self.assertNotIn("私有内容", str(result))
        self.assertEqual(result["accepted_chapters"], 0)
        self.assertEqual(result["accepted_word_count"], 0)
        self.assertEqual(result["planned_chapters"], 2)
        self.assertEqual(result["last_change"], "7")
        self.assertFalse(result["delivery_verified"])
        self.assertEqual(result["release_decision"], "pending")
        self.assertEqual(before, database.read_bytes())
        data = json.loads(self.source.read_bytes())
        data["profile"] = "other"
        self.source.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, "Invalid checkpoint seal"):
            inspect_book(self.root, data_parent=self.base)

    def test_single_run_passes_scoped_approval_to_existing_edition_and_seals_terminal(self):
        self.storage()
        def run(command, env, check):
            self.assertTrue(check)
            self.assertNotIn("R8_BLUEPRINT_REQUIREMENT_REVIEW_SHA256", env)
            self.assertNotIn("R8_BRIEF_TO_EDITION_RECOVERY_CONFIRMED", env)
            if command[-1] == "/opt/blueprint.py":
                self.assertNotIn("R8_BRIEF_TO_EDITION_AUTHORIZATION_CONFIRMED", env)
                self.write(self.source, self.accepted())
            else:
                self.assertEqual(command[-1], "/opt/edition.py")
                self.assertEqual(env["R8_BRIEF_TO_EDITION_AUTHORIZATION_ID"], "book-1")
                self.assertNotIn("R8_BLUEPRINT_ACCEPT_FULL_BOOK", env)
                self.write(self.output, {
                    **self.checkpoint(), "result": "pass", "checkpoint_status": "completed",
                    "edition": {"edition_id": "edition_test"}, "book_review": {"status": "pass"},
                    "human_blind_review": {"status": "pending_reader"},
                    "exports": {"zip": {}, "docx": {}, "epub": {}},
                })
        with patch.object(auto.subprocess, "run", side_effect=run) as child, patch.object(
            audit, "_load_candidate", return_value=(self.payload, {}),
        ), patch.object(auto, "verify_autobook_origin") as origin, patch(
            "scripts.r8_autobook_status._verified_delivery", return_value={"delivery_verified": True},
        ) as delivery:
            result = auto.advance(self.root, self.scope)
            origin.assert_called_once()
            delivery.assert_called_once_with(*origin.call_args.args)
            self.assertTrue(result["delivery_verified"])
            self.assertEqual(result["release_decision"], "pending")
            self.assertEqual(child.call_count, 2)
            with self.assertRaisesRegex(RuntimeError, "Terminal"):
                auto.advance(self.root, self.scope)
            self.assertEqual(child.call_count, 2)

    @patch.object(audit, "_load_candidate")
    def test_resume_reuses_identity_and_refuses_checkpoint_drift(self, load):
        load.return_value = self.payload, {}
        self.storage()
        self.write(self.source, self.accepted())
        self.write(self.output, self.checkpoint())
        env = auto.edition_env(self.root, self.scope)
        self.assertEqual(env["R8_BRIEF_TO_EDITION_RESUME_EXISTING"], "1")
        self.assertEqual(env["R8_BRIEF_TO_EDITION_IDEMPOTENCY_KEY"], self.checkpoint()["idempotency_key"])
        self.source.write_bytes(self.source.read_bytes() + b" ")
        with self.assertRaisesRegex(RuntimeError, "authorized source"):
            auto.edition_env(self.root, self.scope)

    @patch.object(audit, "_load_candidate")
    def test_read_only_resume_checks_scope_and_live_accepted_candidate(self, load):
        self.storage()
        self.write(self.source, self.accepted())
        self.args.resume = True
        load.return_value = self.payload, {}
        self.assertEqual(auto.execute(self.args, self.base)["model_requests"], 0)
        self.assertEqual(load.call_args.kwargs["accepted_revision"], 17)
        self.assertEqual(load.call_args.kwargs["required_model"], self.model)
        load.return_value = {**self.payload, "candidate_revision": 4}, {}
        with self.assertRaisesRegex(RuntimeError, "no longer matches"):
            auto.execute(self.args, self.base)
        self.file.write_bytes(self.file.read_bytes() + b" ")
        with self.assertRaisesRegex(RuntimeError, "original scope"):
            auto.execute(self.args, self.base)

    def test_rejected_or_fabricated_plan_never_launches_edition(self):
        self.storage()
        self.review["overall_status"] = "fail"
        self.write(self.source, self.accepted())
        with patch.object(auto.subprocess, "run") as runner, self.assertRaisesRegex(RuntimeError, "decision"):
            auto.advance(self.root, self.scope)
        runner.assert_not_called()

    @patch.object(audit, "_load_candidate")
    def test_revision_rechecks_a_closed_book_without_granting_authority(self, load):
        from scripts import r8_book_revision, r8_revised_edition

        self.storage()
        self.write(self.source, self.accepted())
        load.return_value = self.payload, {}
        env = auto.runtime_env(self.root, self.scope)
        source = self.checkpoint()
        source["run_binding"].update({
            "blueprint_evidence_sha256": auto.digest(self.source.read_bytes()),
            "storage_paths": {key: env[key] for key in r8_book_revision.FILES},
            "blueprint_run_id": self.evidence["run_id"], "blueprint_revision": 17,
        })
        source["run_binding_sha256"] = auto.digest(source["run_binding"])
        source["blueprint_source"].update(
            evidence_path=str(self.source), brief_sha256=self.evidence["source_brief_sha256"],
        )
        source.update(
            novel_id=self.evidence["novel_id"], user_id=self.evidence["user_id"],
            workflow={"provider": "deepseek", "effective_model": self.model, "authorization_id": "book-1",
                      "authorization_revision": 1, "authorization_expires_at": self.expiry},
            production_authorization={"authorization_id": "book-1", "authorization_revision": 1,
                                      "authorization_expires_at": self.expiry},
            result=None, book_review={"status": "review_required"}, finished_at="test",
            orchestration_terminal={"status": "completed"}, edition=None,
            checkpoint_status="terminal_book_review_not_pass",
        )
        self.write(self.output, source)
        self.assertEqual(auto.verify_autobook_origin(self.root, source), "automatic")
        for key in ("production_authorization", "workflow"):
            changed = copy.deepcopy(source)
            changed[key]["authorization_expires_at"] = "2090-01-01T00:00:00Z"
            with self.assertRaisesRegex(RuntimeError, "authorization period"):
                auto.verify_autobook_origin(self.root, changed)
        with patch.dict(os.environ, env), patch.object(r8_book_revision, "validate_isolated_workspace",
                                                     return_value=self.root):
            r8_book_revision.check_scope(self.root, self.output, auto.digest(self.output.read_bytes()))
        parent = self.root / "revised_edition_test.json"
        source.update(result="pass", checkpoint_status="completed", edition={"status": "frozen"},
                      brief={"target_word_count": 80000}, book_review={"status": "pass"})
        self.write(parent, source)
        parent_hash = auto.digest(parent.read_bytes())
        (self.root / "revision_origin.json").write_text(json.dumps({
            "parent_sha256": parent_hash, "purpose": "isolated_book_revision",
        }))
        with patch.dict(os.environ, env), patch.object(r8_revised_edition, "validate_isolated_workspace"):
            r8_revised_edition.preflight(self.root, parent.name, parent_hash)
            self.source.write_bytes(self.source.read_bytes() + b" ")
            with self.assertRaisesRegex(RuntimeError, "Changed automatic"):
                r8_revised_edition.preflight(self.root, parent.name, parent_hash)
        source["workflow"]["authorization_id"] = "unrelated"
        with self.assertRaisesRegex(RuntimeError, "Unbound"):
            auto.verify_autobook_origin(self.root, source)
