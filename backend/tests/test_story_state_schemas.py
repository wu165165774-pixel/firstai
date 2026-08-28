from __future__ import annotations

import unittest

from pydantic import ValidationError

from app.story_state.schemas import (
    ChapterStateDelta,
    ForeshadowStateDelta,
    KnowledgeStateDelta,
    NovelStateSnapshot,
    RelationshipMetricChange,
    RelationshipStateDelta,
    StateEvidence,
    StoryStatePlan,
    StoryStateSource,
)


def evidence() -> StateEvidence:
    return StateEvidence(
        excerpt="沈雾把钥匙交给林昭，却没有移开警惕的目光。",
        reason="动作与神态共同证明信任发生有限变化。",
        confidence=0.9,
    )


class StoryStateSchemaTests(unittest.TestCase):
    def test_planned_and_occurred_sources_are_separated(self) -> None:
        plan = StoryStatePlan(
            novel_id="novel-1",
            plan_revision=1,
            source=StoryStateSource(
                source_type="full_book_blueprint",
                source_id="run-1:c1",
                source_revision=1,
            ),
        )
        self.assertEqual(plan.source.source_type, "full_book_blueprint")
        with self.assertRaisesRegex(ValidationError, "occurred source"):
            StoryStatePlan(
                novel_id="novel-1",
                plan_revision=1,
                source=StoryStateSource(
                    source_type="accepted_manuscript",
                    source_id="manuscript-1",
                    source_revision=2,
                    chapter_number=3,
                ),
            )

    def test_chapter_delta_requires_exact_accepted_revision(self) -> None:
        delta = ChapterStateDelta(
            delta_id="delta-manuscript-1-r2",
            novel_id="novel-1",
            manuscript_chapter_id="manuscript-1",
            manuscript_revision=2,
            chapter_number=3,
            source=StoryStateSource(
                source_type="accepted_manuscript",
                source_id="manuscript-1",
                source_revision=2,
                chapter_number=3,
            ),
            knowledge_changes=[
                KnowledgeStateDelta(
                    proposition_id="q-killer",
                    statement="林昭隐瞒了北城事件。",
                    perspective="CHARACTER_BELIEF",
                    knowledge_holder_entity_id="shen-wu",
                    before="suspected",
                    after="believed",
                    evidence=evidence(),
                )
            ],
        )
        self.assertEqual(delta.source.source_revision, 2)
        with self.assertRaisesRegex(ValidationError, "coordinates"):
            delta.model_copy(
                update={
                    "source": StoryStateSource(
                        source_type="accepted_manuscript",
                        source_id="manuscript-1",
                        source_revision=1,
                        chapter_number=3,
                    )
                }
            ).model_validate(
                {
                    **delta.model_dump(),
                    "source": {
                        "source_type": "accepted_manuscript",
                        "source_id": "manuscript-1",
                        "source_revision": 1,
                        "chapter_number": 3,
                    },
                }
            )

    def test_relationship_state_is_directional_and_jump_bounded(self) -> None:
        with self.assertRaisesRegex(ValidationError, "above 0.35"):
            RelationshipMetricChange(
                metric="trust",
                before=0.8,
                after=0.2,
                evidence=evidence(),
            )
        relationship = RelationshipStateDelta(
            from_character_entity_id="shen-wu",
            to_character_entity_id="lin-zhao",
            metric_changes=[
                RelationshipMetricChange(
                    metric="trust",
                    before=0.8,
                    after=0.2,
                    evidence=evidence(),
                    allow_large_change=True,
                    large_change_justification="发现林昭亲手销毁证据。",
                )
            ],
            evidence=evidence(),
        )
        self.assertEqual(relationship.from_character_entity_id, "shen-wu")
        with self.assertRaisesRegex(ValidationError, "directional"):
            RelationshipStateDelta(
                from_character_entity_id="shen-wu",
                to_character_entity_id="shen-wu",
                public_relationship_after="更信任自己",
                evidence=evidence(),
            )

    def test_subjective_knowledge_requires_holder(self) -> None:
        with self.assertRaisesRegex(ValidationError, "requires a holder"):
            KnowledgeStateDelta(
                proposition_id="rumor-1",
                statement="城主仍然活着。",
                perspective="RUMOR",
                before="unknown",
                after="believed",
                evidence=evidence(),
            )

    def test_foreshadow_state_machine_rejects_reopening_payoff(self) -> None:
        transition = ForeshadowStateDelta(
            foreshadow_id="FS-031",
            before="seeded",
            after="reinforced",
            evidence=evidence(),
        )
        self.assertEqual(transition.after, "reinforced")
        with self.assertRaisesRegex(ValidationError, "invalid foreshadow"):
            ForeshadowStateDelta(
                foreshadow_id="FS-031",
                before="paid_off",
                after="reinforced",
                evidence=evidence(),
            )

    def test_snapshot_rejects_duplicate_delta_replay(self) -> None:
        with self.assertRaisesRegex(ValidationError, "same delta twice"):
            NovelStateSnapshot(
                novel_id="novel-1",
                snapshot_revision=1,
                through_chapter=3,
                applied_delta_ids=["delta-1", "delta-1"],
                source_digest="a" * 64,
            )


if __name__ == "__main__":
    unittest.main()
