from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.novels.schemas import (
    BookBriefUpdate,
    NovelProjectCreate,
    NovelProjectUpdate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage
from app.story_bible_generation.schemas import (
    StoryBibleAcceptRequest,
    StoryBibleGenerateRequest,
)
from app.story_bible_generation.service import (
    StoryBibleAcceptanceConflictError,
    StoryBibleGenerationService,
)
from app.story_bible_generation.parser import StoryBibleOutputError
from app.story_bible_generation.parser import parse_story_bible_candidate


CANDIDATE = {
    "world": {
        "name": "潮汐城",
        "era": "近未来",
        "premise": "围绕港城档案与事故调查展开的现实悬疑。",
    },
    "characters": [
        {
            "canonical_name": "林澈",
            "role": "主角",
            "goal": "查清事故记录被篡改的原因",
        }
    ],
    "factions": [{"name": "港务调度局", "agenda": "维持秩序"}],
    "locations": [
        {"name": "北堤灯塔", "narrative_function": "关键证据现场"}
    ],
    "rules": [{"name": "潮汐封航", "constraint": "红潮期间全港停航"}],
    "themes": ["责任", "被制造的记忆"],
    "timeline": [{"order": 1, "event": "旧港事故"}],
    "metadata": {"language": "zh-CN"},
}


class FakeAgentManager:
    def __init__(
        self,
        content: str | list[str],
        finish_reasons: list[str] | None = None,
    ) -> None:
        self.contents = content if isinstance(content, list) else [content]
        self.finish_reasons = finish_reasons or ["stop"]
        self.calls = []

    async def execute(self, agent_name, context):
        self.calls.append((agent_name, context))
        content = self.contents[min(len(self.calls) - 1, len(self.contents) - 1)]
        finish_reason = self.finish_reasons[
            min(len(self.calls) - 1, len(self.finish_reasons) - 1)
        ]
        return SimpleNamespace(
            content=content,
            provider=context.provider,
            model=context.model or "deepseek-test",
            finish_reason=finish_reason,
            usage=None,
            latency_ms=10.0,
            metadata={"llm_called": True},
        )


class StoryBibleGenerationServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.storage = NovelProjectStorage(
            str(Path(self.temp.name) / "novels.db")
        )
        self.novel_service = NovelProjectService(self.storage)
        self.project = self.novel_service.create_project(
            NovelProjectCreate(
                user_id="author-1",
                title="潮汐档案",
                premise="灯塔工程师调查被篡改的事故记录。",
            )
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def service(
        self,
        content: str | list[str] = json.dumps(CANDIDATE),
        finish_reasons: list[str] | None = None,
    ):
        return StoryBibleGenerationService(
            novel_service=self.novel_service,
            agent_manager=FakeAgentManager(content, finish_reasons),
        )

    async def test_generation_returns_validated_non_persisted_candidate(self) -> None:
        service = self.service()
        before = self.novel_service.get_story_bible(self.project.novel_id)
        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(
                instruction="根据主题生成完整故事圣经"
            ),
        )
        after = self.novel_service.get_story_bible(self.project.novel_id)

        self.assertFalse(result.persisted)
        self.assertEqual(
            service.agent_manager.calls[0][1].response_format,
            "json_object",
        )
        self.assertEqual(result.metadata["response_format"], "json_object")
        self.assertEqual(result.candidate.themes, CANDIDATE["themes"])
        self.assertEqual(after.revision, before.revision)
        self.assertEqual(after.characters, [])
        self.assertEqual(service.agent_manager.calls[0][0], "planner")
        self.assertIn(
            "Do not invent entity_id fields",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            '"timeline":[{"order":1,"event":""',
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "at most 6 characters",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "upper bounds, not minimum counts",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "Keep world.premise as a concise, non-empty statement",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "do not turn an allowed range or possible cost into a fixed mechanism",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "do not convert bodily, memory, or relationship costs into mandatory human sacrifice",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "Each timeline event must materially change knowledge, resources, relationships, or the characters' available choices",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "Every person named in timeline participants",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertIn(
            "a relationship mention does not satisfy a required character",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertNotIn(
            "without modifying, erasing, moving, or manufacturing it",
            service.agent_manager.calls[0][1].instruction,
        )
        self.assertNotIn(
            "调查只能观察、拍摄、扫描或比对证据",
            service.agent_manager.calls[0][1].instruction,
        )

    def test_evidence_prompt_keeps_required_links_but_not_unsourced_actor_details(self) -> None:
        request = StoryBibleGenerateRequest(
            instruction=(
                "Brief：调查只能观察、拍摄、扫描、测量、比对或引用既有物证记录，"
                "结局必须解释铜铃、封锁令与城主印的因果链。"
            )
        )
        instruction = StoryBibleGenerationService._instruction(
            request,
            {
                "book_brief": {
                    "ending_constraint": (
                        "结局必须解释铜铃暗号、北门封锁令和城主印调换之间的因果链。"
                    )
                }
            },
        )
        self.assertIn("may state causal relationships the Brief explicitly requires", instruction)
        self.assertIn("A required causal relationship is a question", instruction)
        self.assertIn("does not establish any alternative explanation", instruction)
        self.assertIn("Do not infer causation from sequence", instruction)
        self.assertIn(
            "do not invent a culprit, motive, precise method, event time, or private history",
            instruction,
        )
        self.assertIn("城主印 does not authorize a canonical character named 城主", instruction)
        self.assertIn("characters[*].secret", instruction)

    async def test_design_stays_outside_frozen_author_instruction_on_structural_retry(self):
        manager_service = self.service(["invalid", json.dumps(CANDIDATE)])
        raw = '{"cast":[{"name":"陆沙","role":"报务员"}],"answers":[]}'
        request = StoryBibleGenerateRequest(instruction="只生成候选", provider="deepseek")
        result = await manager_service.generate(self.project.novel_id, request, author_design=raw)
        self.assertFalse(result.persisted)
        self.assertEqual(request.instruction, "只生成候选")
        self.assertEqual(len(manager_service.agent_manager.calls), 2)
        self.assertEqual(result.metadata["author_design_sha256"], hashlib.sha256(raw.encode()).hexdigest())
        self.assertEqual(result.metadata["initial_reasoning_effort"], request.reasoning_effort)
        for _, ctx in manager_service.agent_manager.calls:
            self.assertIn("不能扩大简报授权", ctx.instruction)
            self.assertIn("使用相容的关系", ctx.instruction)
            self.assertIn("从结局倒推必需的在场人物", ctx.instruction)
            self.assertIn("旧话如何帮助听者判断", ctx.instruction)
            self.assertTrue(ctx.instruction.endswith(raw))
        self.assertNotIn("陆沙", result.candidate.model_dump_json())

    async def test_credit_timeline_guidance_preserves_author_source_and_raw_design(self):
        service = self.service([json.dumps(CANDIDATE)])
        request = StoryBibleGenerateRequest(instruction="生成候选", provider="deepseek")
        raw = json.dumps({"credit_timeline": {"past": "甲独署", "opening": "只知甲", "ending": "甲乙联署"}})
        result = await service.generate(self.project.novel_id, request, author_design=raw)
        self.assertFalse(result.persisted)
        self.assertEqual(request.instruction, "生成候选")
        prompt = service.agent_manager.calls[0][1].instruction
        self.assertIn("past 对应旧作落款", prompt)
        self.assertIn("opening 只描述当时各人所知", prompt)
        self.assertIn("ending 在末条时间线", prompt)
        self.assertTrue(prompt.endswith(raw))
        self.assertEqual(result.metadata["author_design_sha256"], hashlib.sha256(raw.encode()).hexdigest())

    async def test_direct_author_design_uses_requested_effort_on_the_first_call(self):
        service = self.service([json.dumps(CANDIDATE)])
        request = StoryBibleGenerateRequest(instruction="候选", provider="deepseek", reasoning_effort="none")
        result = await service.generate(self.project.novel_id, request, author_design='{"answers":[]}')
        self.assertEqual(result.metadata["initial_reasoning_effort"], "none")
        self.assertEqual([ctx.reasoning_effort for _, ctx in service.agent_manager.calls], ["none"])
        self.assertFalse(result.persisted)

    def test_delegated_author_layer_mystery_requires_specific_answers_before_clues(self) -> None:
        request = StoryBibleGenerateRequest(
            instruction=(
                "请自行创作人物关系、叫错小名的缘故和图画来历。小名指向者与亡夫必须是两人。"
                "在作者层先想清答案再安排线索。"
            )
        )
        instruction = StoryBibleGenerationService._instruction(request, {})
        self.assertIn("AUTHOR-LAYER MYSTERY ANSWER CONTRACT", instruction)
        self.assertIn("State who did or said what and why", instruction)
        self.assertIn("A vague reference", instruction)
        self.assertIn("Do not leave an expressly delegated core answer", instruction)
        self.assertIn("an exact quoted utterance with", instruction)
        self.assertIn("exact painted portion", instruction)
        self.assertIn("the work they remember doing", instruction)
        self.assertIn("Do not invent memory loss", instruction)
        self.assertIn("Invent only coherent facts needed", instruction)
        self.assertIn("do not add unrelated debts, secrets", instruction)
        self.assertIn("canonical speaker and addressee explicitly labeled", instruction)
        self.assertIn("remembered addressee/name-bearer", instruction)
        self.assertIn("stage recipient may be a different person", instruction)
        self.assertNotIn("陈守义", instruction)
        self.assertNotIn("阿牛", instruction)
        self.assertIn("Never deny the speaker's use of the nickname", instruction)
        self.assertIn("never have the bearer address themself by that nickname", instruction)
        self.assertIn("concrete relationship to the late husband", instruction)
        self.assertIn("the same hidden_truth as the quote", instruction)
        self.assertIn("the observable cue that links the name to the wrong person", instruction)
        self.assertIn("what each relevant person knows at the start", instruction)
        self.assertIn("[说话人全名]对[持有人全名]", instruction)
        self.assertIn("将委托中并列的每个关系对象逐个展开", instruction)
        self.assertIn("后来是谁把小名叫给了谁", instruction)
        self.assertIn("place the painting's completion consistently", instruction)
        self.assertIn("do not duplicate the entire answer in character secrets", instruction)

    def test_delegated_answer_guidance_does_not_supply_another_books_cast_or_mystery(self):
        for subject, included, excluded in (
            ("失踪旅客的身份", "canonical characters", ("nickname", "late husband", "painter")),
            ("叫错乳名的原因", "nickname", ("late husband", "painter")),
            ("画作来历", "painter", ("nickname", "late husband")),
        ):
            request = StoryBibleGenerateRequest(instruction=f"请自行创作{subject}，在作者层先确定答案。")
            context = {"current_story_bible": {"premise": "过期设定涉及叫错小名、亡夫和旧画。"}}
            for prompt in (
                StoryBibleGenerationService._instruction(request, context),
                StoryBibleGenerationService._retry_instruction(
                    request, context, StoryBibleOutputError("invalid timeline"), truncated=False,
                ),
            ):
                with self.subTest(subject=subject):
                    self.assertIn("AUTHOR-LAYER MYSTERY ANSWER CONTRACT", prompt)
                    self.assertIn(included, prompt)
                    for token in (*excluded, "陈守义", "何阿牛"):
                        self.assertNotIn(token, prompt)

    def test_delegated_answer_retry_exempts_one_hidden_truth_field_from_sentence_limit(self) -> None:
        request = StoryBibleGenerateRequest(
            instruction=(
                "请自行创作人物关系、叫错小名的缘故和图画来历。"
                "在作者层先想清答案再安排线索。"
            )
        )
        retry = StoryBibleGenerationService._retry_instruction(
            request,
            {},
            StoryBibleOutputError("candidate timeline answer is incomplete"),
            truncated=False,
        )

        self.assertIn("single timeline[].hidden_truth field", retry)
        self.assertIn("two-sentence limit does not apply to this one designated", retry)
        self.assertIn("specific interest was sacrificed", retry)
        self.assertIn("Do not count a craft role that did not", retry)

    async def test_qwen_generation_uses_compact_inline_json_schema(self) -> None:
        service = self.service()

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(
                instruction="生成完整故事圣经",
                provider="qwen_local",
                model="qwen3:8b",
            ),
        )

        schema = service.agent_manager.calls[0][1].metadata[
            "structured_output_schema"
        ]
        self.assertFalse(result.persisted)
        self.assertEqual(
            schema["required"],
            ["world", "characters", "locations", "rules", "themes"],
        )
        self.assertEqual(schema["properties"]["world"]["required"], ["premise"])
        self.assertEqual(
            schema["properties"]["world"]["properties"]["premise"][
                "minLength"
            ],
            1,
        )
        self.assertEqual(schema["properties"]["characters"]["minItems"], 1)
        self.assertEqual(schema["properties"]["characters"]["maxItems"], 6)
        self.assertEqual(
            schema["properties"]["metadata"],
            {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            schema["properties"]["characters"]["items"]["properties"][
                "metadata"
            ],
            {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        )
        proposal_schema = schema["properties"]["optional_proposals"]["items"]
        self.assertEqual(
            proposal_schema["properties"]["requires_author_approval"]["enum"],
            [True],
        )
        self.assertNotIn("$defs", schema)

        def has_reference(value):
            if isinstance(value, dict):
                return "$ref" in value or any(
                    has_reference(item) for item in value.values()
                )
            if isinstance(value, list):
                return any(has_reference(item) for item in value)
            return False

        self.assertFalse(has_reference(schema))

    async def test_negative_evidence_instruction_does_not_enable_evidence_gate(
        self,
    ) -> None:
        service = self.service()

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(
                instruction="这是东方奇幻故事，不要添加调查或物证保全规则。"
            ),
        )

        self.assertFalse(result.persisted)
        self.assertNotIn("调查只能观察、拍摄、扫描或比对证据", service.agent_manager.calls[0][1].instruction)

    async def test_invalid_json_is_regenerated_once(self) -> None:
        service = self.service(
            [
                '{"world":{"name":"潮汐城" "era":"近未来"}}',
                json.dumps(CANDIDATE, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.world.name, "潮汐城")
        self.assertEqual(result.metadata["generation_attempts"], 2)
        self.assertTrue(result.metadata["structured_output_retried"])
        self.assertIn("not valid JSON", result.metadata["first_output_error"])
        self.assertEqual(len(service.agent_manager.calls), 2)
        self.assertEqual(
            service.agent_manager.calls[0][1].response_format,
            "json_object",
        )
        retry_context = service.agent_manager.calls[1][1]
        self.assertEqual(retry_context.response_format, "json_object")
        self.assertEqual(retry_context.reasoning_effort, "none")
        self.assertEqual(retry_context.temperature, 0.0)
        self.assertEqual(
            retry_context.max_tokens,
            StoryBibleGenerationService.RETRY_MAX_TOKENS,
        )
        self.assertTrue(retry_context.metadata["structured_output_retry"])
        self.assertIn("Regenerate the candidate from scratch", retry_context.instruction)

    async def test_extra_world_property_gets_targeted_schema_retry(self) -> None:
        invalid = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        invalid["world"]["name_note"] = "不属于 Story Bible schema 的字段。"
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(CANDIDATE, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.world.name, "潮汐城")
        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("world.name_note", retry_instruction)
        self.assertIn("additionalProperties=false", retry_instruction)
        self.assertEqual(len(service.agent_manager.calls), 2)

    async def test_location_alias_property_gets_targeted_schema_retry(self) -> None:
        invalid = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        invalid["locations"][0]["aliases"] = []
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(CANDIDATE, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.locations[0].name, "北堤灯塔")
        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("locations.0.aliases", retry_instruction)
        self.assertIn("do not add aliases", retry_instruction)
        self.assertIn("additionalProperties=false", retry_instruction)

    async def test_schema_error_is_regenerated_once(self) -> None:
        invalid = dict(CANDIDATE)
        invalid["timeline"] = [
            {"when": "旧港事故", "summary": "调度记录被篡改"}
        ]
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(CANDIDATE, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.timeline[0].order, 1)
        self.assertEqual(result.metadata["generation_attempts"], 2)
        self.assertIn("failed candidate validation", result.metadata["first_output_error"])

    def test_parser_normalizes_epoch_events_timeline(self) -> None:
        payload = dict(CANDIDATE)
        payload["timeline"] = [
            {
                "epoch": "旧港事故时期",
                "events": ["调度记录被篡改", "林澈发现异常"],
            }
        ]

        candidate = parse_story_bible_candidate(
            json.dumps(payload, ensure_ascii=False)
        )

        self.assertEqual([item.order for item in candidate.timeline], [1, 2])
        self.assertEqual(candidate.timeline[0].event, "调度记录被篡改")
        self.assertEqual(
            candidate.timeline[0].public_knowledge,
            "旧港事故时期",
        )

    def test_parser_normalizes_relationship_strings(self) -> None:
        payload = dict(CANDIDATE)
        payload["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": ["与妹妹相依为命"],
            }
        ]

        candidate = parse_story_bible_candidate(
            json.dumps(payload, ensure_ascii=False)
        )

        self.assertEqual(
            candidate.characters[0].relationships,
            [{"description": "与妹妹相依为命"}],
        )

    async def test_generation_rejects_ungrounded_relationship_person(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "character relationship references an ungrounded character",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    async def test_relationship_name_followed_by_repetition_adverb_is_extracted_correctly(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        relationship = {
            "description": "林澈在追查执行链时与周启反复交涉。",
            "target_name": "周启",
        }
        candidate["characters"] = [
            dict(CANDIDATE["characters"][0], relationships=[relationship]),
            {"canonical_name": "周启"},
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.metadata["generation_attempts"], 1)
        self.assertEqual(
            result.candidate.characters[0].relationships[0]["description"],
            "林澈在追查执行链时与周启反复交涉。",
        )

        relationship["description"] = "林澈在追查执行链时与林昭反复交涉。"
        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "ungrounded character.*description=林昭",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    async def test_generation_rejects_labeled_unregistered_relationship_person(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "证人A"}],
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "character relationship references an ungrounded character",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    async def test_evidence_brief_rejects_timeline_participant_missing_from_cast(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {"canonical_name": "沈璃"},
            {"canonical_name": "林昭"},
        ]
        candidate["timeline"] = [
            {
                "order": 1,
                "event": "核对现有档案记录",
                "participants": ["沈璃", "证人A"],
            }
        ]
        candidate["rules"] = [
            {
                "name": "物证保全",
                "constraint": "调查只能观察或比对物证，不得修改证据。",
            }
        ]
        instruction = (
            "固定悬疑 Brief：沈璃调查林昭留下的物证，按公平推理原则推进。"
        )

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "timeline participant is not listed in characters",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction=instruction),
            )

    async def test_realism_roles_in_descriptions_do_not_replace_relationship_targets(self) -> None:
        for text in ("工作往来", "社工", "居民", "答复中", "听证中", "记录", "年轻时", "小时候", "年少时"):
            with self.subTest(text=text):
                person = dict(CANDIDATE["characters"][0], relationships=[{"description": text}])
                item = dict(CANDIDATE, characters=[person])
                request = StoryBibleGenerateRequest(instruction="生成故事圣经")
                result = await self.service(json.dumps(item)).generate(self.project.novel_id, request)
                self.assertEqual(result.metadata["generation_attempts"], 1)
                person["relationships"][0]["target_name"] = text
                with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character"):
                    await self.service(json.dumps(item)).generate(self.project.novel_id, request)

    async def test_relationship_prose_distinguishes_roles_from_names_in_later_clauses(self):
        request = StoryBibleGenerateRequest(instruction="生成故事圣经")
        for description in ("换筒事务上的对接人，起初把她当小徒弟。", "两人对规矩的看法有分歧。",
                            "因早先的取舍结下心结。", "年轻时的搭档。", "交货时与她当面点清件数。",
                            "病中的师父。", "替师父跑腿的徒弟。", "她认定这个学徒的取舍偏向工坊。"):
            person = dict(CANDIDATE["characters"][0], relationships=[{"description": description}])
            story = dict(CANDIDATE, characters=[person])
            result = await self.service(json.dumps(story)).generate(self.project.novel_id, request)
            self.assertEqual(result.metadata["generation_attempts"], 1)
            person["relationships"][0]["description"] = description + "又与林昭合作。"
            with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character"):
                await self.service(json.dumps(story)).generate(self.project.novel_id, request)

    async def test_paired_tasks_and_habits_do_not_hide_people_in_relationships(self):
        request = StoryBibleGenerateRequest(instruction="生成故事圣经")
        relation = {"target_name": "马长顺"}
        person = dict(CANDIDATE["characters"][0], relationships=[relation])
        story = dict(CANDIDATE, characters=[person, {"canonical_name": "马长顺"}])
        for description in (
            "马长顺负责灯影走位与皮影修补。",
            "他在楼里做灯影走位和皮影修补，两人同楼做事。",
            "她认得他的旧烫疤与左手提灯的习惯，散场后认出了他。",
            "他还记得她袖口的墨点和右手执笔的姿势。",
        ):
            with self.subTest(description=description):
                relation["description"] = description
                result = await self.service(json.dumps(story)).generate(self.project.novel_id, request)
                self.assertEqual(result.metadata["generation_attempts"], 1)
                relation["description"] += "后来又与林昭合作。"
                with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character.*林昭"):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)
        for target, description, reference in (
            ("马长顺", "他负责灯影走位与林昭。", "林昭"),
            ("马长顺", "他认得他的旧烫疤与左青的习惯。", "左青"),
            ("马长顺", "她和皮影修补合作。", "皮影修补"),
            ("马长顺", "她与左手提灯结盟。", "左手提灯"),
            ("皮影修补", "他负责灯影走位与皮影修补。", "皮影修补"),
            ("左手提灯", "她认得他的旧烫疤与左手提灯的习惯。", "左手提灯"),
        ):
            with self.subTest(description=description, target=target):
                relation.update(target_name=target, description=description)
                with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character.*" + reference):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)

    async def test_registered_name_ending_in_conjunction_does_not_create_a_new_person(self):
        request = StoryBibleGenerateRequest(instruction="生成故事圣经")
        relation = {"target_name": "马长顺"}
        person = dict(CANDIDATE["characters"][0], canonical_name="许春和", aliases=["春和"],
                      relationships=[relation])
        story = dict(CANDIDATE, characters=[person, {"canonical_name": "马长顺"}])
        for text in (
            "母女相依，春和敬服母亲的手艺。",
            "春和敬马长顺是母亲的老搭档。",
            "春和想重排帮厨的工钱和班次。",
            "母女二人相依为命，母亲悄悄替人垫钱。",
            "他是春和最信任的帮厨，两人同灶多年。",
            "她一直在替女儿兜底。",
            "春和要重新安排老帮厨的活计，两人为工钱和排班有过争执。",
            "他对春和当家的本事半信半疑，两人常为工钱和位置拌嘴。",
            "两人跟着许春和长大，春和想当家。",
            "他盼春和开店，又为排班和工钱跟她拌嘴。",
            "他因春和席上的决定而满意。",
            "许春和与马长顺常为排班和工钱拌嘴，彼此都不服气。",
            "她把春和当带自己入行的人，婚宴后信任受了损。",
        ):
            with self.subTest(text=text):
                relation["description"] = text
                result = await self.service(json.dumps(story)).generate(self.project.novel_id, request)
                self.assertEqual(result.metadata["generation_attempts"], 1)
        for text in (
            "春和与林昭合作。", "许春和跟林昭合作。", "他盼春和开店，又与林昭合作。",
            "她与马长顺洋合作。", "她和林昭合作。", "他信任林昭。",
            "他是春和最信任的林昭。", "母女相依，又替林昭的朋友垫钱。",
            "他帮林昭的朋友出头。", "他们谈到排班和林昭合作。", "他对林昭当家的本事半信半疑。",
        ):
            with self.subTest(text=text):
                relation["description"] = text
                with self.assertRaisesRegex(StoryBibleOutputError, "林昭|马长顺洋"):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)
        for missing in ("春和", "排班", "母女", "受了损", "马长顺常"):
            with self.subTest(target=missing):
                relation.update(target_name=missing, description="同事。")
                with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character"):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)

    async def test_registered_groups_in_prose_cannot_replace_or_hide_people(self):
        request = StoryBibleGenerateRequest(instruction="生成故事圣经")
        relation = {"target_name": "赵渡", "description": ""}
        person = dict(CANDIDATE["characters"][0], relationships=[relation])
        other = dict(CANDIDATE["characters"][0], canonical_name="赵渡")
        story = dict(CANDIDATE, characters=[person, other],
                     factions=[{"name": "南队", "agenda": "运货"}, {"name": "北队", "agenda": "运客"}])
        for description in (
            "她与南队的赵渡共用泊地。", "两人分属南队与北队，汛期合作。",
            "分属两班，曾因赔偿与赵渡相识。", "他表达不赞同中的支持。",
            "两人由交接转为有亏欠的交情。",
        ):
            with self.subTest(description=description):
                relation["description"] = description
                result = await self.service(json.dumps(story)).generate(self.project.novel_id, request)
                self.assertEqual(result.metadata["generation_attempts"], 1)
                relation["description"] += "还与林昭合作。"
                with self.assertRaisesRegex(StoryBibleOutputError, "林昭"):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)
        for target, text in (
            ("南队", "她与南队合作。"), ("赔偿", "曾是同事。"),
            ("赵渡", "她与西队的赵渡共用泊地。"), ("赵渡", "她与南队的林昭合作。"),
            ("赵渡", "她与南队的赵渡洋合作。"), ("赵渡", "两人分属南队与西队。"),
            ("赵渡", "她与南队合作。"),
        ):
            with self.subTest(target=target, text=text):
                relation.update(target_name=target, description=text)
                with self.assertRaisesRegex(StoryBibleOutputError, "ungrounded character"):
                    await self.service(json.dumps(story)).generate(self.project.novel_id, request)

    async def test_ungrounded_relationship_gets_targeted_retry(self) -> None:
        invalid = dict(CANDIDATE)
        invalid["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]
        valid = dict(CANDIDATE)
        valid["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "与林昭合作"}],
            },
            {"canonical_name": "林昭"},
        ]
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(valid, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.characters[1].canonical_name, "林昭")
        self.assertEqual(result.metadata["generation_attempts"], 2)
        self.assertIn("ungrounded character", result.metadata["first_output_error"])
        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("First finalize the complete characters array", retry_instruction)
        self.assertIn("Every relationship target must exactly equal", retry_instruction)

    async def test_retry_prioritizes_explicitly_required_characters(self) -> None:
        retry_candidate = dict(CANDIDATE)
        retry_candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]
        service = self.service(
            [
                '{"world":{"name":"潮汐城","technology_or_magic":"潮汐术"}}',
                json.dumps(retry_candidate, ensure_ascii=False),
            ]
        )

        with self.assertRaises(StoryBibleOutputError):
            await service.generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(
                    instruction="人物表必须包含林澈和林昭"
                ),
            )

        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn(
            "including every person explicitly required by author_instruction",
            retry_instruction,
        )
        self.assertIn(
            "mentioning a required person in a relationship does not count",
            retry_instruction,
        )

    async def test_future_mentor_ending_retries_before_outline_without_persisting(self):
        self.novel_service.update_book_brief(
            self.project.novel_id,
            BookBriefUpdate(
                expected_project_revision=self.project.revision,
                premise="林澈想自己掌舵。",
                pov_strategy="第三人称限知，跟随林澈。",
                style_guide={"ending": "交代林澈的选择和师徒此后如何相处。"},
            ),
        )
        def proposal(teacher):
            return json.dumps(dict(CANDIDATE, characters=[
                {"canonical_name": "林澈", "relationships": [
                    {"target_name": teacher, "description": f"{teacher}是她的师父，教她掌舵。"},
                ]},
                {"canonical_name": "孟河", "role": "已故船长", "initial_state": "已故，留下海图。"},
                {"canonical_name": "方海", "role": "现任船长"},
            ]), ensure_ascii=False)

        service = self.service([proposal("孟河"), proposal("方海")])
        result = await service.generate(
            self.project.novel_id, StoryBibleGenerateRequest(instruction="生成候选", provider="deepseek"),
        )
        self.assertEqual(result.metadata["generation_attempts"], 2)
        self.assertIn("师徒", service.agent_manager.calls[1][1].instruction)
        self.assertEqual(result.candidate.characters[0].relationships[0]["target_name"], "方海")
        self.assertFalse(result.persisted)
        self.assertEqual(self.novel_service.get_story_bible(self.project.novel_id).characters, [])

    async def test_generation_retries_against_structured_book_brief(self) -> None:
        self.novel_service.update_book_brief(
            self.project.novel_id,
            BookBriefUpdate(
                expected_project_revision=self.project.revision,
                premise="档案修复师沈璃调查一组可识别物证。",
                pov_strategy="以沈璃的第三人称叙述。",
                additional_requirements=["林昭的证词必须影响推理。"],
                ending_constraint=(
                    "结局必须说明北门封锁令、铜铃暗号和城主印之间的因果关系。"
                ),
            ),
        )
        invalid = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        invalid["world"]["technology_or_magic"] = ["紫外线检查"]

        invalid_retry = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        invalid_retry["characters"] = [
            {"canonical_name": "沈璃", "role": "档案修复师"}
        ]
        invalid_retry["world"]["technology_or_magic"] = ["录音设备"]

        valid = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        valid["characters"] = [
            {"canonical_name": "沈璃", "role": "档案修复师"},
            {"canonical_name": "林昭", "role": "证人"},
        ]
        valid["rules"] = [
            {
                "name": "证物保护",
                "constraint": (
                    "调查只能观察、拍摄、扫描或比对证据，不得修改、移动、销毁或制造证据。"
                ),
            }
        ]
        valid["timeline"] = [
            {
                "order": 1,
                "event": "沈璃从原始记录中确认铜铃暗号的使用时间。",
                "participants": ["沈璃"],
            },
            {
                "order": 2,
                "event": "北门封锁令的签发时间与现场记录形成可核对的先后关系。",
                "participants": ["沈璃"],
            },
            {
                "order": 3,
                "event": "城主印的登记记录补足三项线索之间仍待验证的因果链。",
                "participants": ["沈璃"],
            },
        ]
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(invalid_retry, ensure_ascii=False),
                json.dumps(valid, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成完整故事圣经"),
        )

        self.assertEqual(result.metadata["generation_attempts"], 3)
        self.assertEqual(len(result.candidate.timeline), 3)
        self.assertEqual(result.candidate.characters[0].canonical_name, "沈璃")
        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("北门封锁令", retry_instruction)
        self.assertIn("at least 3 distinct events", retry_instruction)
        self.assertIn("world.technology_or_magic[0]", retry_instruction)
        self.assertNotIn("紫外线", retry_instruction)
        self.assertIn("林昭", retry_instruction)
        final_retry_instruction = service.agent_manager.calls[2][1].instruction
        self.assertIn("林昭", final_retry_instruction)
        self.assertIn("world.technology_or_magic[0]", final_retry_instruction)
        self.assertNotIn("录音设备", final_retry_instruction)

    def test_acceptance_rejects_book_brief_ungrounded_evidence(self) -> None:
        self.novel_service.update_book_brief(
            self.project.novel_id,
            BookBriefUpdate(
                expected_project_revision=self.project.revision,
                premise="调查可识别物证中的记录篡改。",
            ),
        )
        invalid = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        invalid["world"]["technology_or_magic"] = ["隐藏录音装置"]
        candidate = parse_story_bible_candidate(
            json.dumps(invalid, ensure_ascii=False)
        )
        service = self.service()
        before = self.novel_service.get_story_bible(self.project.novel_id)
        project = self.novel_service.get_project(self.project.novel_id)
        source_revisions = service._source_revisions(project, before)

        with self.assertRaisesRegex(
            StoryBibleAcceptanceConflictError,
            "Brief-ungrounded evidence term",
        ):
            service.accept(
                self.project.novel_id,
                StoryBibleAcceptRequest(
                    candidate=candidate,
                    source_revisions=source_revisions,
                ),
            )

        self.assertEqual(
            self.novel_service.get_story_bible(self.project.novel_id).revision,
            before.revision,
        )

    async def test_ungrounded_relationship_retry_remains_fail_closed(self) -> None:
        invalid = dict(CANDIDATE)
        invalid["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]
        service = self.service(json.dumps(invalid, ensure_ascii=False))

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "2 automatic retries.*ungrounded character",
        ) as error_context:
            await service.generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

        self.assertEqual(len(service.agent_manager.calls), 3)
        self.assertEqual(len(error_context.exception.rejected_candidates), 3)
        self.assertTrue(
            all(
                item["characters"][0]["relationships"][0]["description"]
                == "林昭"
                for item in error_context.exception.rejected_candidates
            )
        )

    async def test_relationship_description_keeps_abstract_phrase(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "档案之上"}],
            }
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(
            result.candidate.characters[0].relationships[0]["description"],
            "档案之上",
        )

    async def test_compound_name_in_explicit_relationship_target_is_rejected(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"target_name": "欧阳明"}],
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "ungrounded character.*欧阳明",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    async def test_bare_compound_relationship_person_remains_rejected(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "欧阳明"}],
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError, "ungrounded character.*欧阳明"
        ):
            await self.service(json.dumps(candidate, ensure_ascii=False)).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    async def test_retry_distinguishes_permitted_material_from_existence(
        self,
    ) -> None:
        self.novel_service.update_book_brief(
            self.project.novel_id,
            BookBriefUpdate(
                expected_project_revision=self.project.revision,
                pov_strategy="林昭的录音或信件只能作为可核对材料出现。",
            ),
        )
        invalid = dict(CANDIDATE)
        invalid["characters"] = [
            {
                "canonical_name": "林澈",
                "description": "林昭留下的信件可以用来核对说法。",
            }
        ]
        safe_rule = {
            "name": "证据保全",
            "constraint": (
                "调查只能观察、拍摄、扫描或比对证据，不得修改、移动、销毁或制造证据。"
            ),
        }
        invalid["rules"] = [safe_rule]
        valid = dict(CANDIDATE)
        valid["rules"] = [safe_rule]
        service = self.service(
            [
                json.dumps(invalid, ensure_ascii=False),
                json.dumps(valid, ensure_ascii=False),
            ]
        )

        await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("A permitted material format is not confirmation", retry_instruction)
        self.assertIn("characters[0].description", retry_instruction)
        self.assertIn("the exact item exists", retry_instruction)

    async def test_schema_then_grounding_errors_receive_bounded_repairs(self) -> None:
        invalid_schema = dict(CANDIDATE)
        invalid_schema["world"] = {
            "name": "潮汐城",
            "technology_or_magic": "潮汐术",
        }
        invalid_grounding = dict(CANDIDATE)
        invalid_grounding["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]
        valid = dict(CANDIDATE)
        valid["characters"] = [
            {"canonical_name": "林澈"},
            {"canonical_name": "林昭"},
        ]
        service = self.service(
            [
                json.dumps(invalid_schema, ensure_ascii=False),
                json.dumps(invalid_grounding, ensure_ascii=False),
                json.dumps(valid, ensure_ascii=False),
            ]
        )

        result = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.metadata["generation_attempts"], 3)
        self.assertEqual(len(service.agent_manager.calls), 3)
        self.assertIn(
            "ungrounded character",
            service.agent_manager.calls[2][1].instruction,
        )

    async def test_generation_allows_grounded_relationship_and_role_word(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [
                    {"description": "与林昭合作"},
                    {"description": "城主"},
                ],
            },
            {"canonical_name": "林昭"},
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.characters[1].canonical_name, "林昭")

    async def test_generation_allows_unregistered_role_descriptions(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [
                    {"description": "匿名线人"},
                    {"description": "局特工"},
                ],
            }
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(result.candidate.characters[0].canonical_name, "林澈")

    async def test_generation_allows_generic_relationship_descriptions(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [
                    {"description": "被迫同行"},
                    {"description": "旧识"},
                    {"description": "学徒"},
                    {"description": "受其调度"},
                    {"description": "师徒关系"},
                    {"description": "同窗"},
                ],
            }
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )

        self.assertEqual(
            result.candidate.characters[0].relationships[0]["description"],
            "被迫同行",
        )

    async def test_generation_still_rejects_person_named_in_passive_relation(
        self,
    ) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "被林昭救助"}],
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "character relationship references an ungrounded character",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

    def test_acceptance_rejects_ungrounded_relationship_person(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["characters"] = [
            {
                "canonical_name": "林澈",
                "relationships": [{"description": "林昭"}],
            }
        ]
        parsed = parse_story_bible_candidate(
            json.dumps(candidate, ensure_ascii=False)
        )
        service = self.service()
        source_revisions = service._source_revisions(
            self.novel_service.get_project(self.project.novel_id),
            self.novel_service.get_story_bible(self.project.novel_id),
        )

        with self.assertRaisesRegex(
            StoryBibleAcceptanceConflictError,
            "character relationship references an ungrounded character",
        ):
            service.accept(
                self.project.novel_id,
                StoryBibleAcceptRequest(
                    candidate=parsed,
                    source_revisions=source_revisions,
                ),
            )

    def test_parser_merges_duplicate_flattened_world_fields(self) -> None:
        payload = dict(CANDIDATE)
        payload["world"] = {"name": "潮汐城"}
        payload["era"] = "近未来"
        payload["premise"] = "港务系统正在篡改事故记录"

        candidate = parse_story_bible_candidate(
            json.dumps(payload, ensure_ascii=False)
        )

        self.assertEqual(candidate.world.name, "潮汐城")
        self.assertEqual(candidate.world.era, "近未来")
        self.assertEqual(
            candidate.world.premise,
            "港务系统正在篡改事故记录",
        )

    def test_parser_does_not_accept_nested_world_as_root(self) -> None:
        malformed = (
            '{"world":{"name":"潮汐城","era":"近未来"},'
            '"characters":[{"canonical_name":"林澈"}]'
        )

        with self.assertRaisesRegex(StoryBibleOutputError, "not valid JSON"):
            parse_story_bible_candidate(malformed)

    def test_optional_proposals_have_a_dedicated_candidate_field(self) -> None:
        payload = dict(CANDIDATE)
        payload["optional_proposals"] = [
            {
                "proposal_id": "prop-memory-office",
                "title": "记忆事务职位",
                "proposal": "可设定双方各有一名负责记忆事务的代表。",
                "affected_fields": ["factions"],
                "rationale": "让制度冲突落到具体行动者身上。",
                "risks": "可能过早固定组织结构。",
                "requires_author_approval": True,
            }
        ]

        candidate = parse_story_bible_candidate(
            json.dumps(payload, ensure_ascii=False)
        )

        self.assertEqual(len(candidate.optional_proposals), 1)
        self.assertTrue(candidate.optional_proposals[0].requires_author_approval)

    def test_parser_rejects_optional_proposals_nested_in_world_metadata(self) -> None:
        payload = dict(CANDIDATE)
        payload["world"] = {
            "name": "潮汐城",
            "metadata": {"optional_proposals": []},
        }

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "optional_proposals must appear only in the dedicated",
        ):
            parse_story_bible_candidate(json.dumps(payload, ensure_ascii=False))

    def test_acceptance_rejects_unresolved_optional_proposals(self) -> None:
        payload = dict(CANDIDATE)
        payload["optional_proposals"] = [
            {
                "proposal_id": "prop-memory-office",
                "title": "记忆事务职位",
                "proposal": "可设定双方各有一名负责记忆事务的代表。",
                "affected_fields": ["factions"],
                "requires_author_approval": True,
            }
        ]
        candidate = parse_story_bible_candidate(
            json.dumps(payload, ensure_ascii=False)
        )
        service = self.service()
        source_revisions = service._source_revisions(
            self.novel_service.get_project(self.project.novel_id),
            self.novel_service.get_story_bible(self.project.novel_id),
        )

        with self.assertRaisesRegex(
            StoryBibleAcceptanceConflictError,
            "optional proposals requiring author review",
        ):
            service.accept(
                self.project.novel_id,
                StoryBibleAcceptRequest(
                    candidate=candidate,
                    source_revisions=source_revisions,
                ),
            )

    async def test_retry_failure_remains_fail_closed(self) -> None:
        service = self.service(
            ["not-json", "still-not-json"],
            finish_reasons=["length", "length"],
        )

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "first_finish_reason=length, retry_finish_reason=length",
        ):
            await service.generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

        self.assertEqual(len(service.agent_manager.calls), 2)
        self.assertIn(
            "truncated before completion",
            service.agent_manager.calls[1][1].instruction,
        )

    async def test_generation_rejects_empty_core_story_bible(self) -> None:
        service = self.service(
            json.dumps(
                {
                    "world": {},
                    "characters": [],
                    "factions": [],
                    "locations": [],
                    "rules": [],
                    "themes": [],
                    "timeline": [],
                }
            )
        )

        with self.assertRaises(StoryBibleOutputError) as raised:
            await service.generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成故事圣经"),
            )

        message = str(raised.exception)
        self.assertIn("characters", message)
        self.assertIn("locations", message)
        self.assertIn("rules", message)
        self.assertIn("themes", message)

    async def test_location_required_in_initial_request_and_repair(self) -> None:
        service = self.service([json.dumps(dict(CANDIDATE, locations=[])), json.dumps(CANDIDATE)])
        result = await service.generate(
            self.project.novel_id, StoryBibleGenerateRequest(instruction="生成灯塔调查设定"),
        )
        self.assertEqual(result.metadata["generation_attempts"], 2)
        for _, context in service.agent_manager.calls:
            self.assertIn("Required core sections: world, characters, locations, rules, themes", context.instruction)
            self.assertIn("one named location", context.instruction)
            self.assertIn("target_name", context.instruction)
            self.assertNotIn("leave unsupported arrays shorter or empty", context.instruction)
        self.assertIn("Restore locations", service.agent_manager.calls[1][1].instruction)
        self.assertFalse(result.persisted)

    async def test_evidence_brief_requires_non_invasive_story_bible_rule(
        self,
    ) -> None:
        self.novel_service.update_project(
            self.project.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                premise="林澈是灯塔工程师，正在核查被篡改的事故记录。",
                constraints=[
                    "核心谜底必须由可识别物证与证词共同支持。",
                ],
            ),
        )

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "explicit non-invasive evidence preservation rule",
        ):
            service = self.service()
            await service.generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成完整故事圣经"),
            )

        first_instruction = service.agent_manager.calls[0][1].instruction
        retry_instruction = service.agent_manager.calls[1][1].instruction
        self.assertIn("调查只能观察、拍摄、扫描或比对证据", first_instruction)
        self.assertIn("调查只能观察、拍摄、扫描或比对证据", retry_instruction)
        for instruction in (first_instruction, retry_instruction):
            self.assertIn("entity counts are ceilings, not quotas", instruction)
            self.assertIn(
                "The Story Bible is the author-level design layer",
                instruction,
            )
            self.assertIn("may define hidden truth", instruction)
            self.assertIn(
                "Keep author-only truth separate from public knowledge and verified evidence",
                instruction,
            )
            self.assertIn(
                "Any specific forbidden-term list or prohibition",
                instruction,
            )
            self.assertIn(
                "including in character secrets and timeline hidden_truth",
                instruction,
            )
            self.assertIn("audit every canon field", instruction)
            self.assertIn("timeline participants array", instruction)
            self.assertIn("generic social", instruction)
            self.assertIn(
                "Do not add an unsupported evidence carrier",
                instruction,
            )
            self.assertIn(
                "Do not create characters, groups, or locations merely to fill a quota",
                instruction,
            )

    async def test_evidence_brief_accepts_explicit_preservation_rule(
        self,
    ) -> None:
        self.novel_service.update_project(
            self.project.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                premise="林澈是灯塔工程师，正在核查被篡改的事故记录。",
                constraints=[
                    "核心谜底必须由可识别物证与证词共同支持。",
                ],
            ),
        )
        candidate = dict(CANDIDATE)
        candidate["rules"] = [
            {
                "name": "证据保全",
                "constraint": (
                    "调查只能观察、拍摄、扫描和比对物证，"
                    "不得修改、移动、销毁或制造证据。"
                ),
            }
        ]

        result = await self.service(
            json.dumps(candidate, ensure_ascii=False)
        ).generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成完整故事圣经"),
        )

        self.assertEqual(result.candidate.rules[0].name, "证据保全")

    async def test_evidence_brief_rejects_current_physical_evidence_operation(
        self,
    ) -> None:
        self.novel_service.update_project(
            self.project.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                premise="林澈是灯塔工程师，正在核查被篡改的事故记录。",
                constraints=[
                    "核心谜底必须由可识别物证与证词共同支持。",
                ],
            ),
        )
        candidate = json.loads(json.dumps(CANDIDATE, ensure_ascii=False))
        candidate["characters"][0]["description"] = (
            "习惯用铜铃敲击档案柜。"
        )
        candidate["rules"] = [
            {
                "name": "证据保全",
                "constraint": (
                    "调查只能观察、拍摄、扫描和比对物证，"
                    "不得修改、移动、销毁或制造证据。"
                ),
            }
        ]

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "current physical operation",
        ):
            await self.service(
                json.dumps(candidate, ensure_ascii=False)
            ).generate(
                self.project.novel_id,
                StoryBibleGenerateRequest(instruction="生成完整故事圣经"),
            )

    def test_evidence_brief_acceptance_rejects_missing_preservation_rule(
        self,
    ) -> None:
        self.novel_service.update_project(
            self.project.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                premise="林澈是灯塔工程师，正在核查被篡改的事故记录。",
                constraints=[
                    "核心谜底必须由可识别物证与证词共同支持。",
                ],
            ),
        )
        candidate = parse_story_bible_candidate(
            json.dumps(CANDIDATE, ensure_ascii=False)
        )
        service = self.service()
        source_revisions = service._source_revisions(
            self.novel_service.get_project(self.project.novel_id),
            self.novel_service.get_story_bible(self.project.novel_id),
        )

        with self.assertRaisesRegex(
            StoryBibleAcceptanceConflictError,
            "explicit non-invasive evidence preservation rule",
        ):
            service.accept(
                self.project.novel_id,
                StoryBibleAcceptRequest(
                    candidate=candidate,
                    source_revisions=source_revisions,
                ),
            )

    async def test_acceptance_persists_only_after_explicit_review(self) -> None:
        service = self.service()
        generated = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )
        accepted = service.accept(
            self.project.novel_id,
            StoryBibleAcceptRequest(
                candidate=generated.candidate,
                source_revisions=generated.source_revisions,
            ),
        )

        self.assertTrue(accepted.persisted)
        self.assertEqual(accepted.story_bible.revision, 2)
        self.assertEqual(
            accepted.story_bible.characters[0]["canonical_name"],
            "林澈",
        )

    async def test_acceptance_rejects_changed_project_source(self) -> None:
        service = self.service()
        generated = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )
        self.novel_service.update_project(
            self.project.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                premise="已经修改的主题",
            ),
        )

        with self.assertRaises(StoryBibleAcceptanceConflictError):
            service.accept(
                self.project.novel_id,
                StoryBibleAcceptRequest(
                    candidate=generated.candidate,
                    source_revisions=generated.source_revisions,
                ),
            )

    async def test_domain_write_guard_rejects_project_race(self) -> None:
        service = self.service()
        generated = await service.generate(
            self.project.novel_id,
            StoryBibleGenerateRequest(instruction="生成故事圣经"),
        )
        original_update = self.novel_service.update_story_bible

        def racing_update(novel_id, payload, **kwargs):
            self.novel_service.update_project(
                novel_id,
                NovelProjectUpdate(
                    expected_revision=1,
                    premise="并发更新后的主题",
                ),
            )
            return original_update(novel_id, payload, **kwargs)

        self.novel_service.update_story_bible = racing_update
        try:
            with self.assertRaises(Exception) as raised:
                service.accept(
                    self.project.novel_id,
                    StoryBibleAcceptRequest(
                        candidate=generated.candidate,
                        source_revisions=generated.source_revisions,
                    ),
                )
        finally:
            self.novel_service.update_story_bible = original_update

        self.assertIn("project source revision conflict", str(raised.exception))
        self.assertEqual(
            self.novel_service.get_story_bible(self.project.novel_id).revision,
            1,
        )


class StoryBibleGenerationApiTests(unittest.TestCase):
    def test_invalid_model_output_maps_to_502(self) -> None:
        from app.api.v1 import story_bible_generation

        class InvalidOutputService:
            async def generate(self, novel_id, payload):
                from app.story_bible_generation.parser import StoryBibleOutputError

                raise StoryBibleOutputError("invalid Story Bible JSON")

        original = story_bible_generation.service
        story_bible_generation.service = InvalidOutputService()
        try:
            app = FastAPI()
            app.include_router(story_bible_generation.router, prefix="/api/v1")
            response = TestClient(app).post(
                "/api/v1/novels/novel-1/story-bible/generate",
                json={"instruction": "生成故事圣经"},
            )
        finally:
            story_bible_generation.service = original

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "invalid Story Bible JSON")

    def test_openapi_routes_are_registered(self) -> None:
        from app.main import app

        paths = app.openapi()["paths"]
        self.assertIn(
            "/api/v1/novels/{novel_id}/story-bible/generate",
            paths,
        )
        self.assertIn(
            "/api/v1/novels/{novel_id}/story-bible/accept",
            paths,
        )

    def test_generation_adds_no_candidate_tables(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = NovelProjectStorage(
                str(Path(temp_dir) / "novels.db")
            )
            with storage._connect() as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }

        self.assertNotIn("story_bible_candidates", tables)
        self.assertNotIn("story_bible_generation_runs", tables)


if __name__ == "__main__":
    unittest.main()
