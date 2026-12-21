from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.novels.schemas import BookBriefUpdate

from .schemas import (
    FixedBookBriefFixture,
    SUPPORTED_BOOK_BRIEF_PROFILES,
    fixed_book_brief_digest,
)


_FIXED_BOOK_BRIEFS: dict[str, dict[str, Any]] = {
    "mystery": {
        "title": "潮汐档案",
        "genre": "现实悬疑",
        "premise": (
            "港城档案修复师沈璃在整理一批受潮卷宗时，发现失踪记者林昭留下的铜铃暗号。"
            "她沿旧码头、北门封锁令和被调换的城主印追查二十年前的港口事故，必须在保护证人"
            "与公开真相之间选择，并证明每一次反转都来自读者此前可见的线索。"
        ),
        "language": "zh-CN",
        "target_word_count": 80000,
        "style_guide": {
            "narrative_distance": "第三人称限知，紧贴沈璃当下可感知的信息",
            "prose": "克制、清晰，以动作和物证推进，避免连续抽象议论",
            "dialogue": "对话必须带来线索、立场变化或行动后果",
            "chapter_endings": "以已发生事件产生的新问题收束，不预告答案",
        },
        "constraints": [
            "核心谜底必须由揭晓前已经出现的可识别物证与证词共同支持。",
            "超自然解释不得成为案件的最终答案。",
            "未被正文证据支持的角色不得被叙述者直接判定有罪。",
            "未接受章节中的线索不得反向污染已接受时间线。",
            (
                "调查只能观察、拍摄、扫描、测量、比对或引用既有记录；"
                "不得触摸、按压、敲击、移动、拆解、擦拭、取样、激活、"
                "操纵或改变任何既有物证的物理状态。"
            ),
        ],
        "audience": "偏好公平推理、人物抉择与城市历史质感的成年读者",
        "tones": ["克制", "紧张", "潮湿冷峻", "余韵明确"],
        "pov_strategy": (
            "全书以沈璃第三人称限知为主；必要的林昭材料只能作为可核对档案、录音或信件出现，"
            "不进入沈璃尚未知晓的内心视角。"
        ),
        "chapter_target_word_count": 4000,
        "ending_constraint": (
            "结局必须解释铜铃暗号、北门封锁令和城主印调换之间的因果链；沈璃公开可证明的真相，"
            "同时为无法挽回的私人代价承担责任，不以新反派突现收尾。"
        ),
        "additional_requirements": [
            "全书预计二十章，每章至少完成一个可验证的调查状态变化。",
            "关键线索首次出现、误读、纠正和兑现必须能按章节追踪。",
            "林昭的可信度必须通过行为与材料逐步变化，不得一次对白洗清全部嫌疑。",
            "不得重复整段案情回顾填充篇幅。",
        ],
    },
    "fantasy": {
        "title": "灰塔余烬",
        "genre": "东方奇幻",
        "premise": (
            "边境测绘学徒阿岚在坍塌灰塔中唤醒星纹，被迫与守桥人祁夜穿越正在崩裂的云桥。"
            "他们发现王庭龙印以被抹去的边民记忆维持封印；阿岚必须查清自己的血脉为何能改写龙印，"
            "并在解除压迫与释放古老灾厄之间找到有代价的第三条道路。"
        ),
        "language": "zh-CN",
        "target_word_count": 80000,
        "style_guide": {
            "narrative_distance": "第三人称双限知，以阿岚为主、祁夜为辅，章节内不切换",
            "prose": "具象、明快，奇观必须通过身体感受、环境变化和行动后果呈现",
            "magic_exposition": "规则随使用与代价逐步显露，不使用百科式整段说明",
            "chapter_endings": "以选择造成的新局势收束，不靠无来源能力升级制造悬念",
        },
        "constraints": [
            "每次使用星纹都必须产生可追踪的身体、记忆或关系代价。",
            "血脉只能提供能力条件，不能证明角色天生高贵或天然正确。",
            "龙印规则一经正文确认不得无证据改写。",
            "任何危机都不得由首次出现的神器或神祇直接解决。",
        ],
        "audience": "偏好规则明确、角色成长和阵营伦理冲突的青年及成年读者",
        "tones": ["壮阔", "清醒", "危险", "带希望"],
        "pov_strategy": (
            "阿岚承担探索与选择主线；祁夜视角只用于呈现守桥职责和王庭冲突，"
            "同一事件不得通过重复视角复述。"
        ),
        "chapter_target_word_count": 4000,
        "ending_constraint": (
            "终局必须兑现星纹、云桥和龙印三条因果线。阿岚不能无代价恢复所有被抹去的记忆，"
            "而应以可持续的新契约替代王庭封印，并让祁夜作出独立选择。"
        ),
        "additional_requirements": [
            "全书预计二十章，魔法规则、代价和例外都必须有来源章节。",
            "至少三次让阿岚因早先选择承担延迟后果。",
            "阵营角色必须有可理解利益，不把王庭所有成员写成同质反派。",
            "战斗场景必须改变目标、资源、关系或认知，不能只增加篇幅。",
        ],
    },
    "realism": {
        "title": "欠款之后",
        "genre": "当代现实",
        "premise": (
            "社区社工林雯为父亲筹措治疗费时，发现老厂区改造补偿被长期拖欠。"
            "她从医院缴费单、社区听证记录和一段被隐瞒的录音追查执行链，逐渐意识到邻里、"
            "基层工作人员和自己的家庭都被同一套不透明程序裹挟，必须决定公开证据的方式与代价。"
        ),
        "language": "zh-CN",
        "target_word_count": 80000,
        "style_guide": {
            "narrative_distance": "第三人称限知，稳定跟随林雯，不替其他角色宣布真实动机",
            "prose": "准确、克制，避免苦难堆叠和口号式总结",
            "dialogue": "保留职业与代际差异，重要立场必须落实为行动选择",
            "institutions": "以可观察流程、文件和责任交接呈现制度，不虚构具体法条背书",
        },
        "constraints": [
            "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
            "困难角色不得只作为推动主角觉醒的工具。",
            "周启的责任、权限和局限必须由事件证据区分。",
            "不得用偶然巨额捐款、神秘关系或无代价和解解决欠款。",
        ],
        "audience": "关注家庭伦理、基层治理与普通人行动空间的成年读者",
        "tones": ["克制", "温暖", "压迫感", "现实希望"],
        "pov_strategy": (
            "以林雯单一限知推进；父亲、周启和邻居的立场通过对话、文件与行为显现，"
            "不进入未经林雯获知的幕后场景。"
        ),
        "chapter_target_word_count": 4000,
        "ending_constraint": (
            "结局必须交代补偿执行链、父亲治疗安排和林雯公开录音的后果；允许问题只被部分解决，"
            "但不能让单个坏人承担全部制度责任，也不能抹除家庭付出的现实代价。"
        ),
        "additional_requirements": [
            "全书预计二十章，每章推进一项证据、关系或行动状态。",
            "所有关键文件和录音必须记录取得方式与知情范围。",
            "父亲必须保有独立意愿和至少一条不围绕治疗费的生活线。",
            "相似会议和争执场景必须具有不同目标、参与者与不可逆结果。",
        ],
    },
}


def build_fixed_book_brief(profile: str) -> FixedBookBriefFixture:
    """Build a deterministic, read-only Book Brief for an R8 full-book run."""

    if profile not in SUPPORTED_BOOK_BRIEF_PROFILES:
        raise ValueError(
            f"unsupported fixed Book Brief profile: {profile}"
        )
    brief = BookBriefUpdate(
        expected_project_revision=1,
        **deepcopy(_FIXED_BOOK_BRIEFS[profile]),
    )
    return FixedBookBriefFixture(
        profile=profile,
        fixture_digest=fixed_book_brief_digest(profile, brief),
        brief=brief,
    )
