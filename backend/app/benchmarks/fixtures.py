from __future__ import annotations

from dataclasses import dataclass
from app.novels.schemas import ChapterPlan, ChapterPlanSceneBeat
from app.scene_engine import ScenePlan, ScenePlanner


SUPPORTED_FIXTURE_PROFILES = (
    "mystery",
    "romance",
    "fantasy",
    "realism",
)


@dataclass(frozen=True)
class BenchmarkScenario:
    scenario_id: str
    label: str
    target_characters: int
    fixture_profile: str = "mystery"


def build_scenarios(fixture_profile: str = "mystery") -> list[BenchmarkScenario]:
    if fixture_profile not in SUPPORTED_FIXTURE_PROFILES:
        raise ValueError(f"unsupported benchmark fixture profile: {fixture_profile}")
    label_prefix = {
        "mystery": "",
        "romance": "言情",
        "fantasy": "幻想",
        "realism": "现实",
    }[fixture_profile]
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


def _build_fantasy_fixture(target_characters: int) -> tuple[ChapterPlan, ScenePlan]:
    beats = [
        ChapterPlanSceneBeat(
            beat_id="arrival",
            order=1,
            title="灰塔的星纹",
            summary="阿岚进入坍塌的灰塔，发现沉睡多年的星纹正在苏醒。",
            purpose="建立魔法异变目标并让阿岚取得通往云桥的线索。",
            character_ids=["char_alan"],
            location_id="loc_grey_tower",
            metadata={
                "rhythm": "build",
                "required_terms": ["阿岚", "灰塔", "星纹"],
                "reserved_terms": ["云桥", "龙印"],
                "state_change_markers": ["苏醒"],
                "state_change_type": "knowledge",
                "turning_point": "阿岚确认星纹苏醒，并指向禁行的云桥。",
                "exit_state": "阿岚知道灰塔异变与云桥另一端有关。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="crossing",
            order=2,
            title="云桥的试炼",
            summary="阿岚踏上云桥，被守桥人祁夜拦下并要求交出星纹线索。",
            purpose="让线索引发阵营冲突，迫使阿岚决定是否保护祁夜。",
            character_ids=["char_alan", "char_qiye"],
            location_id="loc_cloud_bridge",
            metadata={
                "rhythm": "tension",
                "required_terms": ["云桥", "祁夜"],
                "reserved_terms": ["龙印"],
                "state_change_markers": ["选择", "守护"],
                "state_change_type": "decision",
                "turning_point": "阿岚选择守护祁夜，并共同穿过正在崩裂的云桥。",
                "exit_state": "阿岚暂时与祁夜结盟，准备查明龙印异变。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="reveal",
            order=3,
            title="龙印的裂痕",
            summary="祁夜展示龙印的裂痕，揭露王庭封印正在借阿岚的血脉松动。",
            purpose="揭露异变代价并留下阿岚必须追查自身血脉的下一章问题。",
            character_ids=["char_alan", "char_qiye"],
            location_id="loc_cloud_bridge",
            metadata={
                "rhythm": "revelation",
                "required_terms": ["龙印", "封印"],
                "state_change_markers": ["裂痕", "血脉"],
                "state_change_type": "knowledge",
                "turning_point": "阿岚发现龙印裂痕会回应自己的血脉。",
                "exit_state": "阿岚决定在王庭察觉前查清血脉与封印的关系。",
            },
        ),
    ]
    plan = ChapterPlan(
        chapter_plan_id="benchmark-fantasy-chapter-001",
        novel_id="benchmark-fantasy-novel",
        arc_id="benchmark-fantasy-arc-001",
        volume_number=1,
        arc_number=1,
        chapter_number=7,
        revision=1,
        source_project_revision=1,
        source_story_bible_revision=1,
        source_novel_plan_revision=1,
        source_story_arc_revision=1,
        title="星纹与龙印",
        objective="让灰塔异变从个人探索升级为王庭封印与血脉危机。",
        summary="阿岚追随苏醒的星纹穿过云桥，发现龙印裂痕会回应自己的血脉。",
        pov_character_id="char_alan",
        pov_character_name="阿岚",
        opening_state="阿岚只知道灰塔已经沉寂多年，不明白星纹为何再次发光。",
        closing_state="阿岚决定查清自身血脉与王庭封印的关系。",
        conflict="阿岚需要祁夜带路，却无法判断守桥人是否忠于王庭。",
        reveal="王庭龙印的裂痕会回应阿岚的血脉。",
        hook="封印松动也许不是灾难，而是有人等待已久的召唤。",
        scene_beats=beats,
        target_word_count=target_characters,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    return plan, ScenePlanner().compile(plan)


def _build_realism_fixture(target_characters: int) -> tuple[ChapterPlan, ScenePlan]:
    beats = [
        ChapterPlanSceneBeat(
            beat_id="arrival",
            order=1,
            title="医院的缴费单",
            summary="林雯在医院整理父亲的缴费单，发现老厂区补偿款从未到账。",
            purpose="建立家庭经济压力并让林雯取得第一份可核对的欠款证据。",
            character_ids=["char_linwen"],
            location_id="loc_city_hospital",
            metadata={
                "rhythm": "build",
                "required_terms": ["林雯", "医院", "缴费单"],
                "reserved_terms": ["社区", "录音"],
                "state_change_markers": ["欠款"],
                "state_change_type": "knowledge",
                "turning_point": "林雯确认补偿款欠款足以覆盖父亲下一阶段治疗。",
                "exit_state": "林雯掌握了补偿款未到账的缴费与欠款证据。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="crossing",
            order=2,
            title="社区听证会",
            summary="林雯带着缴费单参加社区听证会，周启劝她接受延期协议。",
            purpose="把家庭困境推向公共冲突，迫使林雯在立即签字与继续追查之间选择。",
            character_ids=["char_linwen", "char_zhouqi"],
            location_id="loc_community_hall",
            metadata={
                "rhythm": "tension",
                "required_terms": ["社区", "周启"],
                "reserved_terms": ["录音"],
                "state_change_markers": ["选择", "签字"],
                "state_change_type": "decision",
                "turning_point": "林雯选择不在延期协议上签字，要求公开原始会议记录。",
                "exit_state": "林雯拒绝私下和解，并迫使周启面对公开记录。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="reveal",
            order=3,
            title="录音里的证词",
            summary="周启交出一段录音，证明改造会议曾承诺优先支付医疗困难家庭。",
            purpose="揭露制度承诺与现实执行的落差，并留下公开证词的代价。",
            character_ids=["char_linwen", "char_zhouqi"],
            location_id="loc_community_hall",
            metadata={
                "rhythm": "revelation",
                "required_terms": ["录音", "改造"],
                # These are explicit alternative evidence phrases for the
                # same knowledge transition. Real prose may describe learning
                # the recorded promise without calling it testimony.
                "state_change_markers": ["证词", "隐瞒", "承诺"],
                "state_change_type": "knowledge",
                "turning_point": "林雯从录音中听见被隐瞒的优先支付承诺。",
                "exit_state": "林雯决定公开证词，同时承担父亲治疗可能继续延误的风险。",
            },
        ),
    ]
    plan = ChapterPlan(
        chapter_plan_id="benchmark-realism-chapter-001",
        novel_id="benchmark-realism-novel",
        arc_id="benchmark-realism-arc-001",
        volume_number=1,
        arc_number=1,
        chapter_number=7,
        revision=1,
        source_project_revision=1,
        source_story_bible_revision=1,
        source_novel_plan_revision=1,
        source_story_arc_revision=1,
        title="欠款与证词",
        objective="让家庭医疗压力升级为对老厂区改造承诺的公开追问。",
        summary="林雯追查父亲的补偿款，在社区听证会上取得一段被隐瞒的会议录音。",
        pov_character_id="char_linwen",
        pov_character_name="林雯",
        opening_state="林雯只知道父亲的治疗费不足，不确定补偿款卡在什么环节。",
        closing_state="林雯决定公开录音证词，并承担继续追查的现实代价。",
        conflict="林雯急需治疗费，但签署延期协议会放弃追查补偿承诺的机会。",
        reveal="改造会议曾承诺优先支付医疗困难家庭，却有人隐瞒了记录。",
        hook="公开录音能推动补偿，也可能让父亲失去眼前唯一的照护资源。",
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
    if fixture_profile == "fantasy":
        return _build_fantasy_fixture(target_characters)
    if fixture_profile == "realism":
        return _build_realism_fixture(target_characters)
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
                "exit_state": "沈璃掌握了指向北门第三班货签的暗号。",
            },
        ),
        ChapterPlanSceneBeat(
            beat_id="crossing",
            order=2,
            title="北门的盘问",
            summary="沈璃带着指向北门第三班货签的暗号前往北门，被守卫盘问并迫使林昭现身。",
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
                "turning_point": "沈璃用暗号指向的北门第三班货签替林昭挡下一句盘问。",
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
