"""Profile-aware constraints shared by the isolated R8 long-book runners."""

from __future__ import annotations


SUPPORTED_PROFILES = frozenset({"mystery", "fantasy", "realism"})
BOOK_PROFILES = SUPPORTED_PROFILES | {"custom"}
FALLBACK_CHAPTER_WORD_COUNT = 4000
REALISM_CHAPTER_CONTINUITY_CONTRACT = (
    "跨章兑现会议或公开范围时，明确区分约定的适用对象、实际受邀者、到场者和接触材料者。"
    "若前章限定了公开对象，后章须用已有材料与行动逐项说明如何通知、识别和核对参与者是否在范围内；"
    "不得把‘到场居民’等泛称直接当作范围已核验。Brief 和前文没有建立的通知渠道、名单或制度程序不得补造；"
    "依据不足时须将范围保留为待核并停止扩大公开。\n"
    "记录材料取得方式或知情范围时，逐项区分已确认事实和待核缺口。‘均已记录’须明确说明未确认项也只是被记为待核，"
    "不能让待核内容看似已闭合。\n"
    "人物的持续生活安排在首次选择后应作为既有状态承接。后章若重复提及，须推进新的、可核对的执行或后果；"
    "只确认安排未变时简要交代，不重演选择过程或反复铺陈相同代价。每章的 summary、scene_beats 与 closing_state"
    "须突出该章新增的行动结果，不能用重复陈述冒充不可逆状态变化。"
)

_PROFILE_RULES = {
    "custom": (
        "仅使用本书 Brief 规定的题材、视角和结局边界。人物的关键选择须有可追踪的动机与后果，"
        "解决核心冲突的条件须提前建立，逐项交代承诺的伏笔；区分作者设计与人物当前所知。"
        "不得引入无依据的解围手段或把未获批准的创作提案当成既定事实。"
    ),
    "mystery": (
        "铜铃、档案、锁槽、锈屑、刻痕和其他既有物证只能被观察、拍照、扫描、测量、"
        "比对或引用既有记录；禁止触摸、按压、敲击、移动、拆解、擦拭、取样、激活，"
        "或使物证物理状态发生变化。Brief 允许某类材料，不等于确认某份具体材料已经存在；"
        "不得无来源补造责任人、动机、证词、设备或流程。"
    ),
    "fantasy": (
        "每次使用星纹都必须落实可追踪的身体、记忆或关系代价；血脉只能提供能力条件，"
        "不能证明角色天生高贵或天然正确；龙印规则一经正文确认不得无证据改写；"
        "危机不得由首次出现的神器或神祇直接解决。阿岚为主视角、祁夜为辅，单章内不得切换视角。"
        "终局方案须遵守本轮 Story Bible 的能力上限、作用时效与燃料本质，不能用新契约之名"
        "直接取消既定代价。至少三组早先选择与后章延迟后果须能按章节追踪，不能把当场损耗"
        "重复计作延迟后果；共同分摊代价须写明承担者、代价与持续执行方式。"
    ),
    "realism": (
        "关键文件、录音和证词必须交代本故事已建立的取得方式与知情范围；不得冒充现实法律意见，"
        "不得在证据未支持时判定角色有罪或宣布其幕后动机。父亲须保有独立意愿和不围绕治疗费的生活线；"
        "相似会议和争执必须在 Novel Plan 的 main_plot 各自落实为可核验不同的目标、参与者、行动和不可逆结果；"
        "purpose 与 summary 写明具体差异，不能只复述 Brief 或用‘再次沟通’代替新动作。后续 Arc 和 Chapter Plan"
        "须沿用并细化这些差异。若两个节拍的目标或结果实质重复，应合并或重规划，不得把重复节拍视为已覆盖。"
        "为便于逐项核验，须将 Brief 原句‘父亲必须保有独立意愿和至少一条不围绕治疗费的生活线。’"
        "逐字写入相关 main_plot.summary/purpose 或人物弧 start_state/end_state，并在同一字段落实具体非治疗事项、父亲主动选择和后果；"
        "只改称角色姓名、改写为同义句或仅写入 metadata 均不能通过覆盖门。涉及相似会议/争执的节拍须明确写出‘不同目标、参与者与不可逆结果’，"
        "随后逐项列明场景对照，不能只写这句结论。困难角色要有独立诉求和行动；如写‘不会只作为推动主角觉醒的工具’，"
        "必须紧接其自身目标、行动与后果，不能让其只替主角解释主题。将这些 Brief 原文锚点放入相关的 main_plot.summary/purpose"
        "或人物弧 start_state/end_state，并在同一字段给出兑现内容；metadata、通用清单和角色对白不计入要求覆盖。"
        "REQ‘困难角色不得只作为推动主角觉醒的工具。’须逐字出现在相应 main_plot summary/purpose 中，紧接角色自己的目标、选择和后果。"
        "REQ‘相似会议和争执场景必须具有不同目标、参与者与不可逆结果。’须逐字出现在对应 main_plot 节拍的 summary/purpose 中，"
        "并逐项写出重复交涉之间实际变化的目标、参与者或不可撤回结果；如果某次交涉没有新的证据或结果，就合并或重规划。"
        "不要为制造区别而补造现实法律依据、制度程序或未建立的证据来源。"
        "保持林雯第三人称限知，不进入她尚未知晓的幕后场景。"
    ),
}


def project_identity(
    profile: str, *, title: str | None, genre: str | None, premise: str | None,
) -> tuple[str, str]:
    """For a new custom book, use the workbench's short premise title when omitted."""
    if profile == "custom":
        return title or " ".join((premise or "").split())[:32].rstrip(), genre or ""
    return title or f"R8 {profile}", genre or profile


def _rules(profile: str) -> str:
    key = profile.strip().lower()
    if key not in BOOK_PROFILES:
        raise ValueError(f"unsupported R8 fixed Book Brief profile: {profile}")
    return _PROFILE_RULES[key]


def planning_token_budgets(profile: str, *, automatic: bool) -> dict[str, int | None]:
    """New requests only. DeepSeek counts reasoning and JSON against the same limit."""
    if profile not in BOOK_PROFILES:
        raise ValueError(f"unsupported R8 fixed Book Brief profile: {profile}")
    long_outline = automatic and profile in {"custom", "realism"}
    return {
        # The realism outline carries one text-bound transition per chapter.
        # Reserve space for its evidence and reasoning in the initial response.
        "story_bible_max_tokens": 32000 if automatic and profile == "realism" else (18000 if automatic else 6500),
        "novel_plan_max_tokens": 32000 if long_outline else (16000 if automatic else 5000),
        "chapter_plan_max_tokens": 24000 if long_outline else None,
    }


def build_generation_instruction(profile: str) -> str:
    continuity = (
        "提纲设计时区分总量、在手量、可用量与已交付量，逐项说明变化依据。成组使用的物品要写明各端由谁持有。"
        "每个经常发生关键行动的场所单独登记，不能用相邻场所代称。"
        "逐项检查 timeline.location，重复出场的具体地点须直接使用 locations.name，"
        "不能只在世界背景介绍。时间线涵盖开篇、造成损失的选择、后果与结局，不能停在起因。"
        "作者明确授权设计的生活细节和人物隐情，在作者层写出具体内容及其伏笔，"
        "角色只能逐步得知。未授权的提案仍须独立列出。"
        "人物分别属于哪一方、得到什么、失去什么，"
        "从人物表到时间线、主线和人物弧须一致。不要为填满字段制造额外秘密。"
        "人物关系须逐条填写 target_name，原样使用另一人物的 canonical_name。"
        "description 用完整短句写两人之间的分歧或共同经历，其他姓名须来自人物表。"
        "对作者限制数量、使用条件或禁止反复处理的关键物件，预先规划退出主线的时点。"
        "退出后用人物选择推进，不要添加同类道具或反复拿它试验。"
        if profile == "custom" else ""
    )
    return build_blueprint_instruction(profile) + continuity


def build_blueprint_instruction(profile: str) -> str:
    return (
        "严格依据当前固定 Book Brief、其中的全部约束和补充要求，生成完整、可执行的全书蓝图。"
        "Story Bible、Novel Plan、Story Arc 与 Chapter Plan 必须使用一致的人物、地点和规则；"
        "人物引用只能来自 Story Bible；固定章节号、Arc 坐标及请求坐标必须原样保留；"
        "章节 scene beat 的 order 从 1 开始连续递增。不得把候选建议或未确认假设写成已发生事实。"
        + _rules(profile)
    )


def build_arc_instruction(profile: str) -> str:
    continuity = (
        "本弧开场只写进弧前已经发生的事。弧末涉及的每次转交、提醒、知情和表态须在本弧转折或此前事件中有来处。"
        "同一事件只安排一次，明确由谁在何时何地完成，下一弧只推进后果。核对时间线指定日期和行动所需路程。"
        "每个 turning_points 的 title 以“第N章：”开头，N 换为本弧范围内的阿拉伯数字章号，按章号顺排。"
        "按 plot_milestones 指定的章号安排事件，只写该章执行的动作。相邻章可以接续同一场。"
        if profile == "custom" else ""
    )
    return (
        "严格按全书编译产物中的固定 Arc 坐标、章节范围、目标及既有章节状态生成；"
        "坐标不得重排或越界，不得引入与 Brief、Story Bible 或 Novel Plan 冲突的新规则。"
        + _rules(profile)
        + continuity
    )


def build_chapter_plan_instruction(profile: str, *, additional: str = "") -> str:
    transition = (
        "opening_state 是第一场开始前一刻，承接上一章 closing_state，不能预写第一场或章末结果。"
        "按场推进，每场从上一场结束之后开始。closing_state 写最后一场后的实际变化。"
        if profile == "custom" else
        "opening_state 必须承接上一章 closing_state，同时体现本章可验证的状态变化；"
        "不得将仅计划发生的事件写成已有事实。"
    )
    instruction = (
        "Chapter Plan 必须逐项回显固定 chapter_number 与 candidate_arc_id；scene_beats 至少 2 项，"
        "order 从 1 连续递增，人物和地点必须来自 Story Bible。"
        + transition
        + _rules(profile)
    )
    if profile == "realism":
        instruction += "\n" + REALISM_CHAPTER_CONTINUITY_CONTRACT
    if profile == "custom":
        instruction += (
            "每个 location_id 须与该场实际发生地相符，不得借用其他登记地。"
            "章末逐项核对尚在手中的关键物品、所在地点、数量与可用条件；交出的物品不得同时仍在手中。"
            "每次换场交代到场依据。弧纲概述覆盖多章，遇到 future_only 同一事件以目标章为准，"
            "即便 hook 也不得提前许诺、交接或试成。对照后面三个节拍检查是否已经写了它们的具体动作。"
            "对照上一章最后一场，已经说过的话、做完的事从后果接起。区分心中决定、当面告知和实际交付。"
            "若总额刚好够某用途，拆出的任何一份都不再足够。若物品封存，先核实是否允许开启再安排检查。"
            "用人物表规范名填写 character_ids，叙述中可用已登记别名。概述、分场和衔接中的次数和时点须一致。"
        )
    if additional.strip():
        if profile.strip().lower() not in {"fantasy", "realism"}:
            raise ValueError("chapter-plan additional instruction requires fantasy or realism")
        instruction += "\n\n本轮隔离审阅附加约束：\n" + additional.strip()
    if len(instruction) > 4000:
        raise ValueError("combined chapter-plan instruction exceeds 4000 characters")
    return instruction


def build_edition_instruction(profile: str, canonical_entity_lines: str) -> str:
    return (
        "严格按照第 {chapter_number} 章《{chapter_title}》的已接受章节规划写作。"
        "只使用当前章节及已接受前文可知信息，正文须推进规划中的状态变化。"
        "每次输出都必须从前一段/前一章的最后一个新后果继续，禁止复制已接受前文的句子、段落、"
        "意象、对白或收束语。正文和审核事实中的实体名称必须严格使用下列 canonical_name，"
        "不得把同一实体改写成未登记的别名或概念名。"
        + _rules(profile)
        + " Story State 义务只能推进其 authorized chapter window 包含当前章号的 ID；"
        "已经在更早章节完成的伏笔、问题或线程不得再次提交 transition。若当前章没有可推进义务，"
        "返回空的对应 changes 数组。\nCANONICAL_ENTITY_NAME_CONTRACT\n"
        + canonical_entity_lines
        + "\nCANONICAL_ENTITY_NAME_CONTRACT_END"
    )


def build_edition_policy_metadata(profile: str) -> dict[str, str]:
    _rules(profile)
    if profile.strip().lower() == "mystery":
        return {"immutable_evidence_contract": "mystery_grounding_v1"}
    return {}
