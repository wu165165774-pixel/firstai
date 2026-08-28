from __future__ import annotations

from dataclasses import dataclass
from app.novels.schemas import ChapterPlan, ChapterPlanSceneBeat
from app.scene_engine import ScenePlan, ScenePlanner


@dataclass(frozen=True)
class BenchmarkScenario:
    scenario_id: str
    label: str
    target_characters: int
    fixture_profile: str = "mystery"


def build_scenarios(fixture_profile: str = "mystery") -> list[BenchmarkScenario]:
    if fixture_profile not in {"mystery", "romance"}:
        raise ValueError(f"unsupported benchmark fixture profile: {fixture_profile}")
    label_prefix = "" if fixture_profile == "mystery" else "言情"
    return [
        BenchmarkScenario("short", f"{label_prefix}短章节", 1200, fixture_profile),
        BenchmarkScenario("medium", f"{label_prefix}中章节", 2400, fixture_profile),
        BenchmarkScenario("long", f"{label_prefix}长章节", 4800, fixture_profile),
    ]


def _build_romance_fixture(target_characters: int) -> tuple[ChapterPlan, ScenePlan]:
    beats = [
        ChapterPlanSceneBeat(
            beat_id="arrival",
            order=1,
            title="旧书店的信笺",
            summary="顾澜在旧书店找到许砚留下的信笺，发现落款比记忆中早了一年。",
            purpose="建立关系追查目标并让顾澜取得第一条情感线索。",
            character_ids=["char_gulan"],
            location_id="loc_old_bookstore",
            metadata={
                "rhythm": "build",
                "required_terms": ["顾澜", "旧书店", "信笺"],
                "reserved_terms": ["雨巷", "戒指"],
                "state_change_markers": ["落款"],
                "state_change_type": "knowledge",
                "turning_point": "顾澜确认信笺来自许砚，却发现落款时间不对。",
                "exit_state": "顾澜知道许砚曾在她不知情时提前准备这封信。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="crossing",
            order=2,
            title="雨巷的重逢",
            summary="顾澜带着信笺走进雨巷，终于与许砚重逢，迫使两人面对未说出口的误会。",
            purpose="让线索带来关系阻力，迫使顾澜在追问与体面之间做选择。",
            character_ids=["char_gulan", "char_xuyan"],
            location_id="loc_rain_alley",
            metadata={
                "rhythm": "tension",
                "required_terms": ["雨巷", "许砚"],
                "reserved_terms": ["戒指"],
                "state_change_markers": ["相信", "信任"],
                "state_change_type": "decision",
                "turning_point": "顾澜选择先听许砚解释，而不是当场撕碎信笺。",
                "exit_state": "顾澜暂时相信许砚并非故意离开，但仍保留疑问。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="reveal",
            order=3,
            title="戒指与旧约定",
            summary="许砚拿出戒指，说明当年失约另有原因，并留下必须共同面对的选择。",
            purpose="揭露更深的关系秘密并留下下一章的情感追问。",
            character_ids=["char_gulan", "char_xuyan"],
            location_id="loc_rain_alley",
            metadata={
                "rhythm": "revelation",
                "required_terms": ["戒指", "约定"],
                "state_change_markers": ["刻痕", "改写"],
                "state_change_type": "knowledge",
                "turning_point": "顾澜发现戒指内侧刻着一段被改过的日期。",
                "exit_state": "顾澜决定查明当年被改写的约定是谁留下的。",
            },
        ),
    ]
    plan = ChapterPlan(
        chapter_plan_id="benchmark-romance-chapter-001",
        novel_id="benchmark-romance-novel",
        arc_id="benchmark-romance-arc-001",
        volume_number=1,
        arc_number=1,
        chapter_number=7,
        revision=1,
        source_project_revision=1,
        source_story_bible_revision=1,
        source_novel_plan_revision=1,
        source_story_arc_revision=1,
        title="信笺与旧约定",
        objective="让一次重逢从误会追查升级为共同面对被改写的约定。",
        summary="顾澜追查信笺，在雨巷与许砚重逢并得知旧约定可能被人改写。",
        pov_character_id="char_gulan",
        pov_character_name="顾澜",
        opening_state="顾澜只知道许砚突然离开，尚不确定他是否有意隐瞒。",
        closing_state="顾澜决定查明被改写的约定是谁留下的。",
        conflict="顾澜不信任许砚，但唯一线索掌握在他手里。",
        reveal="旧约定的日期被人改写，许砚的离开可能另有原因。",
        hook="有人正在利用这段误会掩盖更大的秘密。",
        scene_beats=beats,
        target_word_count=target_characters,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    return plan, ScenePlanner().compile(plan)


def build_chapter_fixture(
    target_characters: int = 2400,
    fixture_profile: str = "mystery",
) -> tuple[ChapterPlan, ScenePlan]:
    """Build a stable three-scene fixture; it never touches project storage."""

    if target_characters < 3:
        raise ValueError("target_characters must allow three scenes")
    if fixture_profile == "romance":
        return _build_romance_fixture(target_characters)
    if fixture_profile != "mystery":
        raise ValueError(f"unsupported benchmark fixture profile: {fixture_profile}")
    beats = [
        ChapterPlanSceneBeat(
            beat_id="arrival",
            order=1,
            title="旧码头的铃声",
            summary="沈璃在旧码头寻找失踪的铜铃，发现林昭留下的暗号。",
            purpose="建立追查目标并让沈璃取得第一条线索。",
            character_ids=["char_shenli"],
            location_id="loc_old_wharf",
            metadata={
                "rhythm": "build",
                "required_terms": ["沈璃", "旧码头", "铜铃"],
                "reserved_terms": ["北门", "城主印"],
                "state_change_markers": ["暗号"],
                "state_change_type": "knowledge",
                "turning_point": "沈璃确认暗号来自林昭。",
                "exit_state": "沈璃掌握了指向北门的暗号。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="crossing",
            order=2,
            title="北门的盘问",
            summary="沈璃带着暗号前往北门，被守卫盘问并迫使林昭现身。",
            purpose="让线索带来阻力，迫使沈璃在信任与真相之间做选择。",
            character_ids=["char_shenli", "char_linzhao"],
            location_id="loc_north_gate",
            metadata={
                "rhythm": "tension",
                "required_terms": ["北门", "林昭"],
                "reserved_terms": ["城主印"],
                # These are explicit alternative evidence phrases for the
                # same decision state transition; the validator accepts any
                # one, while the benchmark keeps the choice auditable.
                "state_change_markers": ["选择", "决定"],
                "state_change_type": "decision",
                "turning_point": "沈璃选择替林昭挡下一句盘问。",
                "exit_state": "沈璃暂时替林昭隐瞒了暗号来源。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="reveal",
            order=3,
            title="印记与反转",
            summary="林昭展示城主印的缺口，证明北城封锁并非意外。",
            purpose="揭露更大的问题并留下下一章的追问。",
            character_ids=["char_shenli", "char_linzhao"],
            location_id="loc_north_gate",
            metadata={
                "rhythm": "revelation",
                "required_terms": ["城主印", "封锁"],
                "state_change_markers": ["缺口"],
                "state_change_type": "knowledge",
                "turning_point": "沈璃发现封锁命令来自城主印的伪造。",
                "exit_state": "沈璃决定查明伪造城主印的人。",
            },
        ),
    ]
    plan = ChapterPlan(
        chapter_plan_id="benchmark-chapter-001",
        novel_id="benchmark-novel",
        arc_id="benchmark-arc-001",
        volume_number=1,
        arc_number=1,
        chapter_number=7,
        revision=1,
        source_project_revision=1,
        source_story_bible_revision=1,
        source_novel_plan_revision=1,
        source_story_arc_revision=1,
        title="铜铃与北门",
        objective="让线索从个人追查升级为北城封锁之谜。",
        summary="沈璃追查铜铃，穿过北门并得知封锁命令可能是伪造的。",
        pov_character_id="char_shenli",
        pov_character_name="沈璃",
        opening_state="沈璃只知道铜铃失踪，尚不确定林昭是否可信。",
        closing_state="沈璃决定查明伪造城主印的人。",
        conflict="沈璃不信任林昭，但唯一线索掌握在他手里。",
        reveal="北城封锁命令可能来自伪造的城主印。",
        hook="有人正在利用封锁掩盖更大的行动。",
        scene_beats=beats,
        target_word_count=target_characters,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    return plan, ScenePlanner().compile(plan)
