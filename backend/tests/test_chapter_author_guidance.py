from __future__ import annotations

import unittest

from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.grounding import ChapterWorkflowGrounding
from app.workflows.schemas import ChapterWorkflowRequest


class ChapterAuthorGuidanceTests(unittest.TestCase):
    def context(self, metadata, stage="review", grounding=None):
        request = ChapterWorkflowRequest(
            user_id="test-user", novel_id="test-novel", instruction="Write next.",
            metadata=metadata, use_memory=False,
        )
        return ChapterWorkflow._context(
            request, grounding=grounding, instruction="Stage instruction.",
            stage=stage, round_index=1, reasoning_effort="none", temperature=0,
            max_tokens=1000,
        )

    def test_guidance_is_preserved_in_every_stage_without_truncation(self):
        guidance = "source-start\n" + "source middle\n" * 400 + "source-end"
        for grounding in (None, ChapterWorkflowGrounding(message="Plan", metadata={})):
            for stage in ("draft", "review", "rewrite", "continuation", "critic"):
                with self.subTest(stage=stage, grounded=grounding is not None):
                    context = self.context(
                        {"chapter_instruction_suffix": guidance}, stage, grounding,
                    )
                    messages = [m for m in context.messages if m.metadata.get("source")
                                == "author_chapter_guidance"]
                    self.assertEqual(len(messages), 1)
                    self.assertIn(guidance, messages[0].content)
                    self.assertIn("guidance alone does not prove a fact", messages[0].content)
                    self.assertEqual(context.instruction, "Stage instruction.")

    def test_missing_or_empty_guidance_preserves_existing_context(self):
        for metadata in ({}, {"chapter_instruction_suffix": None},
                         {"chapter_instruction_suffix": " \n"}):
            with self.subTest(metadata=metadata):
                self.assertFalse(self.context(metadata).messages)

    def test_invalid_guidance_is_not_silently_discarded(self):
        for value in ({"instructions": "unvalidated"}, ["unvalidated"], 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "must be a string"):
                    self.context({"chapter_instruction_suffix": value})
