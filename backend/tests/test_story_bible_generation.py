from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.novels.schemas import NovelProjectCreate, NovelProjectUpdate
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
    "world": {"name": "潮汐城", "era": "近未来"},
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
            model=context.model or "qwen3:8b",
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
        self.assertIn("normally 4-6 characters", service.agent_manager.calls[0][1].instruction)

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
        retry_context = service.agent_manager.calls[1][1]
        self.assertEqual(retry_context.reasoning_effort, "none")
        self.assertEqual(retry_context.temperature, 0.0)
        self.assertEqual(
            retry_context.max_tokens,
            StoryBibleGenerationService.RETRY_MAX_TOKENS,
        )
        self.assertTrue(retry_context.metadata["structured_output_retry"])
        self.assertIn("Regenerate the candidate from scratch", retry_context.instruction)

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
