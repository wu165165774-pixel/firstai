from __future__ import annotations

from typing import Any

from .schemas import (
    BlueprintArcAllocation,
    BlueprintChapterAllocation,
    BlueprintDirectorCharacterArcMilestone,
    BlueprintDirectorForeshadowWindow,
    BlueprintDirectorNarrativeQuestion,
    BlueprintDirectorPlotMilestone,
    BlueprintDirectorStageDirective,
    BlueprintFullBookCompilation,
    BlueprintGlobalStoryDirectorPlan,
    BlueprintNarrativeRhythm,
    BlueprintRun,
    BlueprintStoryStageAllocation,
    BlueprintStoryStageName,
    BlueprintVolumeAllocation,
)


class FullBookBlueprintCompiler:
    """Deterministic candidate-only whole-book coordinate compiler."""

    VERSION = "full_book_budget_v1"
    _STAGE_FOCUS = {
        "setup": "建立世界、人物常态、主线目标与核心冲突入口。",
        "rise": "扩大行动范围与代价，让第一次上升形成可追踪因果。",
        "first_failure": "制造第一次重大失败，证明旧策略不足并留下后果。",
        "revelation": "推进关系变化与秘密揭露，重写角色对局势的理解。",
        "reversal": "让力量格局和行动方向发生反转，升级不可回避的代价。",
        "low_point": "压缩资源与选择，把人物推入最低谷并迫使其作出决定。",
        "final_push": "汇合主线、人物弧与关键承诺，连续推进终局行动。",
        "climax_resolution": "完成高潮、兑现核心问题，并为主要后果留出收束。",
    }
    _RHYTHM_PATTERNS: dict[
        BlueprintStoryStageName,
        tuple[BlueprintNarrativeRhythm, ...],
    ] = {
        "setup": ("quiet", "build", "build"),
        "rise": ("build", "tension", "release"),
        "first_failure": ("tension", "climax", "aftermath"),
        "revelation": ("quiet", "build", "revelation", "aftermath"),
        "reversal": ("build", "tension", "revelation"),
        "low_point": ("tension", "aftermath", "quiet"),
        "final_push": ("build", "tension", "tension"),
        "climax_resolution": (
            "build",
            "tension",
            "climax",
            "aftermath",
            "release",
        ),
    }
    _EMOTIONAL_TARGETS: dict[BlueprintStoryStageName, str] = {
        "setup": "好奇与轻微不安",
        "rise": "希望增长，同时感到代价逼近",
        "first_failure": "挫败、震动与策略失效",
        "revelation": "关系动摇与认知重组",
        "reversal": "失控感与被迫转向",
        "low_point": "失落、孤立与艰难决断",
        "final_push": "决心、汇合与不可逆推进",
        "climax_resolution": "高压兑现、余波与情绪收束",
    }

    @staticmethod
    def _allocate_positive(total: int, weights: list[int]) -> list[int]:
        if not weights or total < len(weights):
            raise ValueError(
                "Allocation requires at least one unit for every bucket."
            )
        normalized = [max(int(weight), 1) for weight in weights]
        remaining = total - len(normalized)
        weight_total = sum(normalized)
        raw = [remaining * weight / weight_total for weight in normalized]
        floors = [int(value) for value in raw]
        result = [1 + value for value in floors]
        remainder = remaining - sum(floors)
        order = sorted(
            range(len(normalized)),
            key=lambda index: (-(raw[index] - floors[index]), index),
        )
        for index in order[:remainder]:
            result[index] += 1
        return result

    @staticmethod
    def _stage(chapter_number: int, chapter_count: int) -> BlueprintStoryStageName:
        progress = chapter_number / chapter_count
        if progress <= 0.10:
            return "setup"
        if progress <= 0.25:
            return "rise"
        if progress <= 0.35:
            return "first_failure"
        if progress <= 0.55:
            return "revelation"
        if progress <= 0.70:
            return "reversal"
        if progress <= 0.85:
            return "low_point"
        if progress <= 0.95:
            return "final_push"
        return "climax_resolution"

    @classmethod
    def _rhythm(
        cls,
        chapter_number: int,
        chapter_count: int,
        stage: BlueprintStoryStageName,
    ) -> BlueprintNarrativeRhythm:
        if chapter_count >= 5 and chapter_number >= chapter_count - 4:
            terminal: tuple[BlueprintNarrativeRhythm, ...] = (
                "build",
                "tension",
                "climax",
                "aftermath",
                "release",
            )
            return terminal[chapter_number - (chapter_count - 4)]
        if chapter_number == chapter_count:
            return "release"
        if chapter_number == chapter_count - 1:
            return "climax"
        pattern = cls._RHYTHM_PATTERNS[stage]
        return pattern[(chapter_number - 1) % len(pattern)]

    @classmethod
    def _global_director(
        cls,
        run: BlueprintRun,
        *,
        chapters: list[BlueprintChapterAllocation],
        story_stages: list[BlueprintStoryStageAllocation],
    ) -> BlueprintGlobalStoryDirectorPlan:
        assert run.novel_plan_result is not None
        plan = run.novel_plan_result.candidate
        chapter_count = len(chapters)
        climax_stage = story_stages[-1]
        climax_rhythm_chapters = [
            item.chapter_number
            for item in chapters
            if item.rhythm == "climax"
        ]
        climax_chapter_start = min(
            climax_stage.target_chapter_start,
            max(climax_rhythm_chapters, default=chapter_count),
        )
        mainline_goal = plan.story_premise or run.book_brief.premise
        core_conflict = plan.core_conflict or run.book_brief.premise
        central_question = plan.central_question or (
            f"{mainline_goal}最终能否实现？"
        )
        themes = list(dict.fromkeys(plan.themes))
        if not themes and run.story_bible_result is not None:
            themes = list(
                dict.fromkeys(run.story_bible_result.candidate.themes)
            )

        beats = sorted(
            plan.main_plot,
            key=lambda item: (item.order, item.beat_id),
        )
        plot_milestones: list[BlueprintDirectorPlotMilestone] = []
        for index, beat in enumerate(beats):
            if len(beats) == 1:
                progress = 0.2
            else:
                progress = 0.1 + 0.82 * index / (len(beats) - 1)
            target_chapter = min(
                chapter_count,
                max(1, round(chapter_count * progress)),
            )
            plot_milestones.append(
                BlueprintDirectorPlotMilestone(
                    beat_id=beat.beat_id,
                    order=beat.order,
                    title=beat.title,
                    objective=beat.purpose or beat.summary,
                    target_chapter=target_chapter,
                    character_ids=list(beat.character_ids),
                )
            )

        revelation = next(
            (
                item
                for item in story_stages
                if item.stage == "revelation"
            ),
            story_stages[len(story_stages) // 2],
        )
        midpoint_chapter = (
            revelation.target_chapter_start
            + revelation.target_chapter_end
        ) // 2
        character_milestones = [
            BlueprintDirectorCharacterArcMilestone(
                character_id=arc.character_id,
                character_name=arc.character_name,
                desire=arc.desire,
                need=arc.need,
                start_state=arc.start_state,
                midpoint_shift=(
                    arc.midpoint_shift or arc.internal_conflict
                ),
                midpoint_chapter=midpoint_chapter,
                end_state=arc.end_state,
                resolution_chapter_start=climax_chapter_start,
                resolution_chapter_end=climax_stage.target_chapter_end,
            )
            for arc in plan.character_arcs
        ]

        progress_chapters = [
            item.target_chapter_end
            for item in story_stages
            if item.stage in {"rise", "revelation", "reversal"}
            and item.target_chapter_end < climax_chapter_start
        ]
        questions = [
            BlueprintDirectorNarrativeQuestion(
                question_id="NQ-MAIN-001",
                question=central_question,
                open_chapter=1,
                progress_chapters=progress_chapters,
                expected_resolution_chapter_start=climax_chapter_start,
                expected_resolution_chapter_end=(
                    climax_stage.target_chapter_end
                ),
            )
        ]

        foreshadow_windows = []
        setup_lead = max(2, chapter_count // 10)
        for index, milestone in enumerate(plot_milestones, start=1):
            if milestone.target_chapter < 3:
                continue
            setup_start = max(1, milestone.target_chapter - setup_lead)
            setup_end = max(setup_start, milestone.target_chapter - 2)
            reinforce = milestone.target_chapter - 1
            foreshadow_windows.append(
                BlueprintDirectorForeshadowWindow(
                    foreshadow_id=f"FS-PLAN-{index:03d}",
                    intended_payoff=(
                        milestone.title
                        + (
                            f"：{milestone.objective}"
                            if milestone.objective
                            else ""
                        )
                    ),
                    setup_chapter_start=setup_start,
                    setup_chapter_end=setup_end,
                    reinforce_chapters=(
                        [reinforce] if reinforce > setup_end else []
                    ),
                    payoff_chapter_start=milestone.target_chapter,
                    payoff_chapter_end=milestone.target_chapter,
                )
            )

        stage_directives = []
        for index, stage in enumerate(story_stages):
            milestones = [
                item
                for item in plot_milestones
                if stage.target_chapter_start
                <= item.target_chapter
                <= stage.target_chapter_end
            ]
            stage_chapters = chapters[
                stage.target_chapter_start - 1 : stage.target_chapter_end
            ]
            objective = (
                "推进关键节拍："
                + "、".join(item.title for item in milestones)
                if milestones
                else stage.director_focus
            )
            theme_focus = (
                [themes[index % len(themes)]] if themes else []
            )
            stage_directives.append(
                BlueprintDirectorStageDirective(
                    story_stage=stage.stage,
                    target_chapter_start=stage.target_chapter_start,
                    target_chapter_end=stage.target_chapter_end,
                    mainline_objective=objective,
                    core_conflict_pressure=(
                        f"{core_conflict}；{stage.director_focus}"
                    ),
                    emotional_target=cls._EMOTIONAL_TARGETS[
                        stage.stage
                    ],
                    theme_focus=theme_focus,
                    rhythm_sequence=list(
                        dict.fromkeys(
                            item.rhythm for item in stage_chapters
                        )
                    ),
                    required_plot_beat_ids=[
                        item.beat_id for item in milestones
                    ],
                )
            )

        return BlueprintGlobalStoryDirectorPlan(
            source_candidate_revision=run.candidate_revision,
            mainline_goal=mainline_goal,
            core_conflict=core_conflict,
            central_question=central_question,
            themes=themes,
            ending_direction=plan.ending_direction,
            ending_constraint=run.book_brief.ending_constraint,
            climax_chapter_start=climax_chapter_start,
            climax_chapter_end=climax_stage.target_chapter_end,
            plot_milestones=plot_milestones,
            character_arc_milestones=character_milestones,
            narrative_questions=questions,
            foreshadow_windows=foreshadow_windows,
            stage_directives=stage_directives,
        )

    @classmethod
    def compile(
        cls,
        run: BlueprintRun,
        *,
        preferred_arc_chapter_count: int = 8,
        fallback_chapter_word_count: int = 3000,
        tolerance_ratio: float = 0.05,
    ) -> BlueprintFullBookCompilation:
        if run.novel_plan_result is None:
            raise ValueError("Full-book compilation requires Novel Plan candidate.")
        if run.candidate_revision < 1:
            raise ValueError("Full-book compilation requires candidate revision.")
        if not 2 <= preferred_arc_chapter_count <= 50:
            raise ValueError(
                "preferred_arc_chapter_count must be between 2 and 50."
            )
        if not 500 <= fallback_chapter_word_count <= 100_000:
            raise ValueError(
                "fallback_chapter_word_count must be between 500 and 100000."
            )
        if not 0.0 <= tolerance_ratio <= 0.25:
            raise ValueError("tolerance_ratio must be between 0 and 0.25.")

        target_word_count = int(run.book_brief.target_word_count)
        if target_word_count < 1:
            raise ValueError("Book Brief target_word_count must be positive.")
        preferred_chapter_word_count = int(
            run.book_brief.chapter_target_word_count
            or fallback_chapter_word_count
        )
        chapter_count = max(
            1,
            (target_word_count + preferred_chapter_word_count // 2)
            // preferred_chapter_word_count,
        )
        chapter_words = [target_word_count // chapter_count] * chapter_count
        for index in range(target_word_count % chapter_count):
            chapter_words[index] += 1

        plan = run.novel_plan_result.candidate
        volume_plans = list(plan.volume_plans)
        if volume_plans:
            volume_count = min(len(volume_plans), chapter_count)
            volume_plans = volume_plans[:volume_count]
            volume_weights = [
                int(item.target_word_count or 0) or 1
                for item in volume_plans
            ]
        else:
            volume_count = min(
                chapter_count,
                max(1, (target_word_count + 119_999) // 120_000),
            )
            volume_weights = [1] * volume_count
        volume_chapter_counts = cls._allocate_positive(
            chapter_count,
            volume_weights,
        )

        chapters: list[BlueprintChapterAllocation] = []
        arcs: list[BlueprintArcAllocation] = []
        volumes: list[BlueprintVolumeAllocation] = []
        chapter_cursor = 1
        for volume_index, volume_chapter_count in enumerate(
            volume_chapter_counts
        ):
            volume_number = volume_index + 1
            volume_start = chapter_cursor
            volume_end = volume_start + volume_chapter_count - 1
            arc_count = max(
                1,
                (volume_chapter_count + preferred_arc_chapter_count - 1)
                // preferred_arc_chapter_count,
            )
            arc_chapter_counts = cls._allocate_positive(
                volume_chapter_count,
                [1] * arc_count,
            )
            arc_cursor = volume_start
            for arc_index, arc_chapter_count in enumerate(arc_chapter_counts):
                arc_number = arc_index + 1
                arc_start = arc_cursor
                arc_end = arc_start + arc_chapter_count - 1
                for chapter_number in range(arc_start, arc_end + 1):
                    stage = cls._stage(chapter_number, chapter_count)
                    chapters.append(
                        BlueprintChapterAllocation(
                            chapter_number=chapter_number,
                            volume_number=volume_number,
                            arc_number=arc_number,
                            target_word_count=chapter_words[
                                chapter_number - 1
                            ],
                            story_stage=stage,
                            rhythm=cls._rhythm(
                                chapter_number,
                                chapter_count,
                                stage,
                            ),
                        )
                    )
                volume_plan: Any = (
                    volume_plans[volume_index]
                    if volume_index < len(volume_plans)
                    else None
                )
                objective_hint = (
                    volume_plan.purpose
                    or volume_plan.core_conflict
                    or plan.core_conflict
                    if volume_plan is not None
                    else plan.core_conflict
                )
                arcs.append(
                    BlueprintArcAllocation(
                        volume_number=volume_number,
                        arc_number=arc_number,
                        target_chapter_start=arc_start,
                        target_chapter_end=arc_end,
                        target_chapter_count=arc_chapter_count,
                        target_word_count=sum(
                            chapter_words[arc_start - 1 : arc_end]
                        ),
                        stage_start=cls._stage(arc_start, chapter_count),
                        stage_end=cls._stage(arc_end, chapter_count),
                        objective_hint=objective_hint,
                    )
                )
                arc_cursor = arc_end + 1
            volume_plan = (
                volume_plans[volume_index]
                if volume_index < len(volume_plans)
                else None
            )
            volumes.append(
                BlueprintVolumeAllocation(
                    volume_number=volume_number,
                    title=volume_plan.title if volume_plan is not None else "",
                    target_chapter_start=volume_start,
                    target_chapter_end=volume_end,
                    target_chapter_count=volume_chapter_count,
                    target_word_count=sum(
                        chapter_words[volume_start - 1 : volume_end]
                    ),
                    arc_count=arc_count,
                )
            )
            chapter_cursor = volume_end + 1

        story_stages: list[BlueprintStoryStageAllocation] = []
        stage_start = 1
        for index, chapter in enumerate(chapters, start=1):
            is_boundary = (
                index == chapter_count
                or chapters[index].story_stage != chapter.story_stage
            )
            if not is_boundary:
                continue
            stage_end = index
            story_stages.append(
                BlueprintStoryStageAllocation(
                    stage=chapter.story_stage,
                    target_chapter_start=stage_start,
                    target_chapter_end=stage_end,
                    target_chapter_count=stage_end - stage_start + 1,
                    target_word_count=sum(
                        chapter_words[stage_start - 1 : stage_end]
                    ),
                    director_focus=cls._STAGE_FOCUS[chapter.story_stage],
                )
            )
            stage_start = index + 1

        compiled_word_count = sum(item.target_word_count for item in chapters)
        delta = compiled_word_count - target_word_count
        tolerance_words = max(1, int(target_word_count * tolerance_ratio))
        validation_messages = [
            "chapter_coordinates_continuous",
            "arc_coordinates_unique",
            "word_budget_exact",
        ]
        if chapter_count >= 5:
            validation_messages.append(
                "terminal_rhythm_has_build_tension_climax_aftermath_release"
            )
        else:
            validation_messages.append(
                "short_book_terminal_rhythm_reduced"
            )
        global_director = cls._global_director(
            run,
            chapters=chapters,
            story_stages=story_stages,
        )
        validation_messages.append("global_director_contract_compiled")
        return BlueprintFullBookCompilation(
            run_id=run.run_id,
            candidate_revision=run.candidate_revision,
            source_revisions=run.source_revisions,
            compiler_version=cls.VERSION,
            target_word_count=target_word_count,
            compiled_word_count=compiled_word_count,
            word_count_delta=delta,
            tolerance_ratio=tolerance_ratio,
            within_tolerance=abs(delta) <= tolerance_words,
            preferred_chapter_word_count=preferred_chapter_word_count,
            chapter_count=chapter_count,
            volume_count=len(volumes),
            arc_count=len(arcs),
            volumes=volumes,
            arcs=arcs,
            story_stages=story_stages,
            global_director=global_director,
            chapters=chapters,
            validation_messages=validation_messages,
        )
