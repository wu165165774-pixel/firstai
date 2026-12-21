from __future__ import annotations

import re

from app.planner.schemas import NovelPlanCandidate

from .chronology import volume_event_violations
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

    VERSION = "full_book_budget_v4"

    @staticmethod
    def is_per_chapter_progression_requirement(requirement: str) -> bool:
        """Identify explicit Brief requirements that demand chapter-by-chapter movement."""

        compact = re.sub(r"[\s，,。；;：:！!？?、]", "", requirement)
        if "每章" not in compact or re.search(
            r"(?:不得|禁止|不要|避免|不应|不可|不必|无需|不用|不需要)每章"
            r"|每章(?:不应|不可|不必|无需|不用|不需要)(?:推进|进展|改变|变化|状态变化)",
            compact,
        ):
            return False
        return any(
            marker in compact
            for marker in ("推进", "状态变化", "进展", "改变", "变化")
        )

    @classmethod
    def has_per_chapter_progression_requirement(cls, brief) -> bool:
        return any(
            cls.is_per_chapter_progression_requirement(requirement)
            for requirement in (
                *getattr(brief, "constraints", []),
                *getattr(brief, "additional_requirements", []),
            )
        )

    @staticmethod
    def arc_objective(
        allocation: BlueprintArcAllocation,
        director: BlueprintGlobalStoryDirectorPlan,
    ) -> str:
        """A volume's final outcome is not the objective of each of its arcs."""
        owned = [
            f"第{beat.target_chapter}章《{beat.title}》"
            for beat in director.plot_milestones
            if allocation.target_chapter_start <= beat.target_chapter <= allocation.target_chapter_end
        ]
        if owned:
            return "本弧按章完成：" + "、".join(owned)
        return "推进本弧内的铺垫或已有选择的后果，留下具体变化，不提前执行后续节拍。"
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
    def _chapter_count(target: int, preferred: int) -> int:
        return max(1, (target + preferred // 2) // preferred)

    @classmethod
    def _volume_ranges(cls, count: int, weights: list[int]) -> list[tuple[int, int]]:
        ranges = []
        start = 1
        for size in cls._allocate_positive(count, weights):
            ranges.append((start, start + size - 1))
            start += size
        return ranges

    @classmethod
    def volume_guidance(cls, run: BlueprintRun, *, fallback_chapter_word_count: int | None = None) -> str:
        """Give the planner the compiler's inclusive boundaries, including on retries."""
        brief = run.book_brief
        total = brief.target_word_count
        preferred = brief.chapter_target_word_count or fallback_chapter_word_count
        if not total or not preferred:
            return ""
        count = cls._chapter_count(total, preferred)
        if count < 2:
            return ""

        def describe(weights: list[int], beats: list[int]) -> str:
            parts = []
            for n, (start, end) in enumerate(cls._volume_ranges(count, weights), 1):
                section = f"第{n}卷{weights[n - 1]}字，第{start}至{end}章"
                if beats:
                    section += "，对应节拍章号" + str([b for b in beats if start <= b <= end])
                parts.append(section)
            return "；".join(parts)

        chapter_progression_required = cls.has_per_chapter_progression_requirement(
            brief
        )
        if chapter_progression_required:
            chapter_rule = (
                f"作者有逐章推进要求，main_plot 必须覆盖第1章至第{count}章，"
                "每章至少有一个目标章号准确、内容不同的主线节拍。"
                "允许同一章安排多个不同节拍，不能漏章或用元数据说明代替节拍。"
            )
        else:
            chapter_rule = (
                f"节拍少于{count}个时，按剧情进度在全书范围安排，"
                "不能直接把序号抄成章号。"
            )
        rule = (
            f"\n按全书字数与章长计算共{count}章。卷的首尾章都归本卷，下一卷从尾章加一开始。"
            "每卷先分一章，余章按各卷字数比例分配，零头大的优先，同余按卷序。"
            "main_plot 的 order 是节拍序号，target_chapter 是全书章号。"
        ) + chapter_rule + (
            "先选定每卷的转折和结尾位置，再在各卷章号范围内安排节拍，给铺垫和后果留出章节。"
            "按 target_chapter 将节拍标题逐个放入所属卷的 major_events，逐卷核对卷末与下卷开头。"
        )
        for event in reversed(run.events):
            if event.event_type != "blueprint_stage_failed" or event.payload.get("stage") != "novel_plan":
                continue
            candidate = event.payload.get("rejected_candidate")
            if not isinstance(candidate, dict) or not str(event.payload.get("error")).startswith(
                "Novel Plan volume allocation mismatch:"
            ):
                break
            volumes = candidate.get("volume_plans") or []
            weights = [v.get("target_word_count") for v in volumes if isinstance(v, dict)]
            if (not 2 <= len(volumes) == len(weights) <= count
                    or not all(type(w) is int and w > 0 for w in weights) or sum(weights) != total):
                break
            beats = [b["target_chapter"] for b in candidate.get("main_plot") or []
                     if isinstance(b, dict) and type(b.get("target_chapter")) is int]
            return rule + "上次未通过的候选若沿用原字数和节拍章号，准确归属如下（仅供修正，非正史）。" + describe(weights, beats)
        # Examples only. The author and the model still choose how many volumes to use.
        examples = []
        for n in range(2, min(3, count) + 1):
            base, remainder = divmod(total, n)
            examples.append(describe([base + int(i < remainder) for i in range(n)], []))
        return rule + "以下仅为可选的等分示例，卷数与比例以作者要求和情节为准。改变字数须重算范围。\n" + "\n".join(examples)

    @classmethod
    def volume_alignment_failure(
        cls, run: BlueprintRun, *, plan: NovelPlanCandidate | None = None,
        fallback_chapter_word_count: int | None = None,
    ) -> str:
        errors = cls.volume_alignment_errors(run, plan=plan, fallback_chapter_word_count=fallback_chapter_word_count)
        return "Novel Plan volume allocation mismatch: " + " | ".join(errors[:5]) if errors else ""

    @classmethod
    def volume_alignment_errors(
        cls, run: BlueprintRun, *, plan: NovelPlanCandidate | None = None,
        fallback_chapter_word_count: int | None = None,
    ) -> list[str]:
        """Check unambiguous event references in a new multi-volume proposal."""
        if plan is None and run.novel_plan_result:
            plan = run.novel_plan_result.candidate
        if not run.story_bible_result:
            return []
        return volume_event_violations(
            run.book_brief, run.story_bible_result.candidate, plan,
            fallback_chapter_word_count=fallback_chapter_word_count,
        )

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

    @staticmethod
    def _character_midpoint(shift: str, *, default: int, chapter_count: int) -> int:
        """Honor a single leading chapter assignment. Leave relative dates and ranges alone."""
        match = re.match(r"^\s*第\s*([0-9]+)\s*章\s*", shift)
        if not match:
            return default
        rest = shift[match.end():]
        if (re.search(r"第\s*[0-9零〇一二三四五六七八九十百千两]+\s*章", rest)
                or re.match(r"(?:以前|以后|之前|之后|前后|左右|上下|前|后|起|至|到|或|[~～—–-])", rest)):
            return default
        chapter = int(match[1])
        if not 1 <= chapter <= chapter_count:
            raise ValueError(f"Novel Plan midpoint_shift chapter {chapter} outside 1..{chapter_count}.")
        return chapter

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
        explicit_targets = [beat.target_chapter for beat in beats]
        has_explicit_targets = any(value is not None for value in explicit_targets)
        if has_explicit_targets and any(value is None for value in explicit_targets):
            raise ValueError(
                "Novel Plan plot milestone target_chapter values must be "
                "provided for every beat or for none."
            )
        resolved_targets = (
            [int(value) for value in explicit_targets]
            if has_explicit_targets
            else []
        )
        if resolved_targets:
            if any(value > chapter_count for value in resolved_targets):
                raise ValueError(
                    "Novel Plan plot milestone target_chapter exceeds the "
                    "compiled chapter count."
                )
            if resolved_targets != sorted(resolved_targets):
                raise ValueError(
                    "Novel Plan plot milestone target_chapter values must "
                    "follow plot beat order."
                )
        for index, beat in enumerate(beats):
            if resolved_targets:
                target_chapter = resolved_targets[index]
            elif len(beats) == 1:
                target_chapter = min(
                    chapter_count,
                    max(1, round(chapter_count * 0.2)),
                )
            else:
                progress = index / (len(beats) - 1)
                target_chapter = min(
                    chapter_count,
                    max(1, round(1 + (chapter_count - 1) * progress)),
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
                midpoint_chapter=cls._character_midpoint(
                    arc.midpoint_shift, default=midpoint_chapter, chapter_count=chapter_count,
                ),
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
            cutoff = (chapter_count * 9 + 9) // 10
            setup_start = min(setup_start, cutoff)
            setup_end = min(setup_end, cutoff)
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
        chapter_count = cls._chapter_count(target_word_count, preferred_chapter_word_count)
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
        arcs = [
            arc.model_copy(update={"objective_hint": cls.arc_objective(arc, global_director)})
            for arc in arcs
        ]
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
