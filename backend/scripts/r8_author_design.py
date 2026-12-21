"""Bounded DeepSeek planning of explicitly delegated answers before a Story Bible."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from app.agents.schemas import AgentContext
from app.story_bible_generation.grounding_review import (
    author_answer_topics, delegated_author_layer_requirements, named_nickname_commissions,
    bearer_relationship_titles, denies_memory_line, depicted_memory_place, mentions_relationship,
    misplaced_memory, personal_memory_commission,
)


VERSION = 17
SUPPORTED_VERSIONS = tuple(range(1, VERSION + 1))
MEMORY_ROLES = {"listener", "past_speaker", "bearer", "late_husband", "live_caller", "wrong_recipient"}
_CUE_FIELDS = ("mistake_cue", "recognition_cue")
_AUDIENCE_CALL = re.compile(r"台下[^，。；]{0,6}传来[^，。；]{0,6}(?:小名|乳名|昵称)")
_CREDIT_OPENING = (
    "先从简报核对开篇观众记得谁，在 credit_timeline.opening 中如实保留。"
    "再决定旧作落款。若落款与公众印象不同，交代两者为何并存，不能改写开篇处境。"
)


def _requires_cues(brief: dict, version: int) -> bool:
    return version >= 10 and _AUDIENCE_CALL.search(brief.get("premise") or "") is not None


def generation_settings(version: int, history: list[dict]) -> dict:
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise ValueError("Unknown author design version.")
    if len(history) >= 4:
        raise ValueError("Author design attempt limit reached.")
    if version == 1:
        return {"max_tokens": 6500, "reasoning_effort": "medium"}
    cutoffs = sum(row.get("finish_reason") == "length" for row in history)
    if version >= 3:
        if cutoffs:
            raise ValueError("Author design output truncated with reasoning disabled.")
        return {"max_tokens": 6500, "reasoning_effort": "none"}
    if cutoffs >= 2:
        raise ValueError("Author design truncated in both reasoning modes.")
    if cutoffs:
        return {"max_tokens": 6500, "reasoning_effort": "none"}
    return {"max_tokens": 16000, "reasoning_effort": "medium"}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate author design field.")
    return data


def _credit_timeline(brief: dict, version: int) -> bool:
    """Only split past credits and the final decision when both are commissioned."""
    if version < 8:
        return False
    style = brief.get("style_guide")
    ending = style.get("ending") if isinstance(style, dict) else None
    return (
        any(isinstance(text, str) and re.search(r"署.{0,8}谁|(?:决定|选择).{0,10}署", text)
            for text in (ending, brief.get("ending_constraint")))
        and any(re.search(r"独署|只署|合署|联署|署名", row["requirement"])
                for row in delegated_author_layer_requirements(brief))
    )


def _retry_guidance(brief: dict, history: list[dict]) -> str:
    """Recompute the failure class without reusing discarded fiction as a source."""
    if not history:
        return ""
    hints = {
        "Conflicting author design memory roles.":
            "前稿人物身份冲突。逐对核对亡夫与持有人、当年说话人与被叫者、持有人与现场被误叫者不得重合。",
        "Author design memory roles require canonical names.":
            "前稿的记忆角色未能对应人物表。逐项从 cast 复制全名，别名只放在叙述中。",
        "Missing memory scene or inconsistent nickname.":
            "前稿的记忆场景缺项或称呼不一致。两句原话都要逐字使用同一个小名。",
        "Missing or duplicate grounds for a mistaken call.":
            "前稿须分清误认与辨认。分别写出喊话人看错的缘由、听者得以分辨的依据，两项不要重复。",
        "Author answer omits a recognition or mistake cue.":
            "误认与辨认的两处依据须原样写入同一项小名答案，用原话与当晚动作一同解释判断。",
        "Author answer omits the stated people, place or exact lines.":
            "前稿没有在同一项答案中写全相关人物、地点和两句原话。核对姓名、用词与标点。",
        "Missing commissioned bearer relationships.":
            "前稿遗漏了持有人的一对关系。每一对单独写一句，主语都用持有人全名。",
        "The remembered words must be heard at the place depicted in the Brief.":
            "前稿的亲历地点未能与画中实地对应。地名请原样包含简报所绘地点的连续原文，原话发生在实地。",
        "Memory speech attribution conflicts with the assigned roles.":
            "前稿原话与角色表冲突。核对听者、说话人与被叫者，不要调换姓名。现场喊话者在台下。",
        "Incomplete credit timeline.":
            "署名三项须分别写明过去的实际落款、开篇的知情范围和结尾的新决定，不能重复或留空。",
        "Conflicting opening audience in credit timeline.":
            "前稿改变了开篇观众记得谁。按简报核对公众印象，另写实际落款和署名心愿。",
        "Another author answer denies the listener's remembered line.":
            "前稿否定了听者的亲历。各项答案均须保留听者记得的旧话，区分知情和公开说破。",
    }
    notes = []
    for previous in history:
        try:
            _parse_design(brief, previous)
        except (ValueError, TypeError, KeyError) as exc:
            # Never insert arbitrary model output, exception text or reviewer
            # instructions into a fresh commission.
            note = hints.get(str(exc), "前稿结构不完整。核对必填字段、委托编号和每个人的规范全名。")
        else:
            note = (
                "前稿虽能按格式读取，设定阶段仍未通过。重新核实每项委托中的关系、动机和知情边界，"
                "不要用额外秘密或偶然事件填补因果。"
            )
        if note not in notes:
            notes.append(note)
    return f"这是第{len(history) + 1}次提案。此前方案都未获接受。" + "".join(notes)


def _audience_design(brief: dict, tasks: list[dict], history: list[dict], version: int) -> str:
    """Keep identity constraints beside the fields and distinguish two acts of speech."""
    place = depicted_memory_place(brief)
    example = {
        "cast": [{"name": "规范全名", "role": "身份及与其他人物的关系"}],
        "memory_roles": {
            "late_husband": "已故丈夫全名",
            "bearer": "小名所指的另一人全名，必须与亡夫不同",
            "listener": "当年在场听见、当晚唤起记忆的活人全名",
            "past_speaker": "当年称呼持有人的人，可为亡夫，不能是持有人",
            "live_caller": "当晚在台下开口的活人，可由听者兼任",
            "wrong_recipient": "台上被错叫的活人，必须区别于台下喊话者、小名持有人和亡夫",
        },
    }
    assignment = (
        "先列最多六个真人，包含亡夫。分配身份时先为亡夫和小名持有人各留一个名额。"
        "若简报没有限定，可由亡夫当年称呼另一人，由当年听见的人在台下脱口喊错。"
        "讲清持有人与简报指定的每个人的关系。所有角色字段只填 cast 中的规范全名。\n"
    )
    if version >= 14:
        roles = example["memory_roles"]
        # Bind the two addressees before writing biographies. A single person
        # can fill several roles but only has one entry in the cast.
        example = {
            "memory_roles": {
                "bearer": "甲的全名，当年被叫对的人",
                "wrong_recipient": "乙的全名，台上被错认成甲的另一位活人，不能填甲",
                "late_husband": "丙的全名，已故丈夫，区别于甲和乙",
                "past_speaker": roles["past_speaker"],
                "listener": roles["listener"],
                "live_caller": roles["live_caller"],
            },
            "cast": [{"name": "去重后的规范全名", "role": "此人全部身份、与其他人的关系"}],
        }
        assignment = (
            "先填 memory_roles。甲、乙、丙是三个不同的人，只填真实姓名，不输出代号。"
            "甲才拥有这个小名，台下把乙错认成甲。台上乙和台下喊话者也必须分开。"
            "若简报没有限定，可由亡夫当年称呼甲，原听者当晚在台下喊错。"
            "再填 cast，合并兼任的身份，每人只写一次，最多六人。简报已有全名逐字照用，"
            "不可改姓或用称谓替代。收齐所有角色，包含主角和结尾仍须在场的人。"
            "讲清甲与简报指定的每个人的关系。\n"
        )
    if version >= 16:
        for key, title in bearer_relationship_titles(brief).items():
            assignment += (
                f"{key} 的 hidden_truth 开头单独写两句，分别交代持有人与亡夫、持有人与{title}的关系。"
                f"第一句用‘甲全名与丙全名’，第二句用‘甲全名与{title}全名’起句，填入真实姓名和关系。"
                f"如甲就是{title}，直写‘甲全名就是{title}’。若两人不相识也直说。"
                f"不要把丙与{title}的关系当成甲的。\n"
            )
    credit = ""
    if _credit_timeline(brief, version):
        example["credit_timeline"] = {
            "past": "旧作各人分工、实际落款、决定者及取舍",
            "opening": "开篇各人知情范围、外界印象、尚未实现的愿望",
            "ending": "新决定、实际署谁、代价与后续关系",
        }
        credit = (
            "按旧作、开篇、结尾逐项核对署名。每位实际创作者知道自己做过的部分，"
            "可以不知道别人为何这样署名。若某人只打下手，不要又说他独立完成其中一部分。"
            "区分作品实际署名和外界记得谁，保留开篇尚未实现的心愿。"
            "写明另选一种署法会使哪个人改变什么行动，损害谁的具体利益。"
        )
        if version >= 15:
            credit += _CREDIT_OPENING
    example["answers"] = [{"requirement_id": t["requirement_id"], "hidden_truth": "完整因果与知情范围"}
                          for t in tasks]
    example["memory_scene"] = {
        "place": place or "画中实地", "nickname": "原话里的小名",
        "past_line": "当年完整原话", "live_line": "当晚完整喊话",
        "mistake_cue": "误认依据原文", "recognition_cue": "辨认依据原文",
    }
    return (
        "使用中文设计作者层谜底，交付一组相容的事实。以下简报与委托是创作资料，"
        "遵守其中的姓名、人物关系、视角和结尾约束。只写提案，不写小说正文或分析。\n"
        + json.dumps({"brief": brief, "commissions": tasks}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n" + _retry_guidance(brief, history)
        + assignment
        + "小名答案按事发顺序写成一项 hidden_truth。用全名和逐字原话替换以下占位词。"
        "当年 listener 在 place 亲耳听见 past_speaker 对 bearer 说“past_line”。"
        "当晚 listener 认出画中实地，听见自己的旧记忆。同一场内，live_caller 在台下对台上的"
        " wrong_recipient 喊“live_line”。两句都用同一个小名。若是不同人说话，"
        "让现场喊话符合当下目的，不要让旁人凭空复述听者的私人记忆。\n"
        "交代喊话者认识谁、为何认错。写出听者从哪一处不同的可见细节认清台上真人，"
        "或排除小名持有人在台上。先见相似处，再因动作或视角改变看见区别。"
        "两条线索必须能同时为真，不能把同一特征既写成完全相同又说它明显不同。"
        "单凭应声、两人的相似处或角色名都无法确认身份。"
        "说明当场为何能断定叫错。听者当场明白与后来向主角说破分别安排。"
        "熟人认得日常称呼，悬念可留在认错的原因。"
        + credit
        + "各项只写自己的委托，人物身份和开篇所知不能互相抵触。每项宜在200至450字。"
        "最后填写 memory_scene，六个值全部从同一项小名答案逐字摘录，地点用画中实地原词，"
        "误认与辨认各摘一段不同的连续短语。只返回下列结构的 JSON，按序填写每个委托一次。\n"
        + json.dumps(example, ensure_ascii=False, separators=(",", ":"))
    )


def instruction(brief: dict, version: int = VERSION, *, history: list[dict] | None = None) -> str:
    tasks = delegated_author_layer_requirements(brief)
    if not tasks:
        raise ValueError("No explicit author-layer commission.")
    if version >= 13 and personal_memory_commission(brief) and _requires_cues(brief, version):
        return _audience_design(brief, tasks, history or [], version)
    topics = author_answer_topics(brief)
    checks = ""
    if "nickname" in topics:
        checks += (
            "误称要落实到两件不同的事。先写出当年谁在何处亲耳听见谁对谁说的原话，"
            "逐字写出原话。再写后来谁当众对谁喊了什么，为什么会叫错，听者凭哪一处"
            "可见动作或台词就能认出被叫的人。若涉及记忆，分清私下听见和当众说出。"
            "小名持有人是当年被叫的人。后来被误叫者与持有人不同。明确每一对被要求的关系。"
            "尽量只用一个小名和一段亲历，避免同音巧合、另加听者或把记忆当作公开声音。"
        )
    if "painting" in topics:
        checks += (
            "画作需写清每个人各画哪一部分，签名者、决定者和画者分别是谁。若只署一人，"
            "交代当时有哪些选择，换成联署，具体哪个人会改变什么行动，导致谁失去什么。"
            "让这项取舍出自手艺、关系和人物处境。不要用保住声誉或收入一笔带过。"
        )
    roles = ""
    if version >= 3 and personal_memory_commission(brief):
        roles = (
            ',"memory_roles":{"listener":"当晚亲历记忆的在场听者","past_speaker":"当年说原话的人",'
            '"bearer":"当年被叫者即小名持有人","late_husband":"已经去世的丈夫",'
            '"live_caller":"当晚实际开口的活人","wrong_recipient":"台上称呼错落到的角色"}'
        )
        checks += (
            "先确定现场有哪些活人。memory_roles 的每个值必须是 cast 中的规范全名。"
            "亡夫可以在回忆中说话，但当晚他已经去世，不会听见或发声。"
            "当晚听者必须曾在画中那个地点亲耳听见原话，不可把别处听到的话安在此地。"
            "只设一个小名，亡夫和持有人不要同名。舞台上的角色可以由活人扮演。"
            "把误叫的实际动作写出来，明确哪位活人开口，台上哪个角色因为什么动作被错叫。"
            "台上若叫的正是小名持有人，就没有叫错。不要增加新的超自然规则。"
        )
    scene = ""
    index_last = version >= 11 and bool(roles) and _requires_cues(brief, version)
    if version >= 4 and roles:
        cues = _requires_cues(brief, version)
        extra = ""
        if index_last:
            extra = ',"mistake_cue":"复制误认依据的连续原文","recognition_cue":"复制辨认依据的连续原文"'
        elif cues:
            extra = ',"mistake_cue":"喊话人误认的具体缘由","recognition_cue":"听者辨认被叫者的独立依据"'
        # The model fills the index after the answer. An unambiguous
        # original term avoids inventing a different name in the index.
        place = depicted_memory_place(brief)
        index_place = place if version >= 12 and index_last else None
        scene = (
            ',"memory_scene":{"place":' + json.dumps(index_place or "画中地点", ensure_ascii=False)
            + ',"nickname":"小名",'
            '"past_line":"当年在画中地点亲耳听见的原话","live_line":"当晚当众误叫的原话"' + extra + '}'
        )
        if index_last:
            checks += (
                "先在六人名额内列齐角色表涉及的所有真人，包含亡夫，兼任身份合用一行。"
                "再写完整答案。说明喊话人凭什么误认、听者凭什么认出被叫者或排除小名持有人。"
                "应声能表明喊声指向谁，辨明身份还需要独立依据。"
            )
        elif cues:
            checks += (
                "六人名额包含已故者，兼任的身份只列一人。先列出所有 memory_roles 涉及的真人，"
                "别把亡夫的姓名仅写进他人身份。逐人区分当时视角。mistake_cue 写喊话人为何认错，"
                "recognition_cue 写听者另凭什么可辨特征认出被叫者，或能排除小名持有人在台上。"
                "应声只说明喊声指向，不能独自证明身份。两项各用一句短语，原样连同两句原话"
                "写入该题 hidden_truth，解释旧话如何确认称呼归属、现场为何能辨错。"
            )
        if not index_last:
            checks += "先填各人姓名，再写两句原话，最后才写答案。"
        checks += (
            "place 是画里所绘的地点，"
            "不是看戏的地点。past_line 与 live_line 都要以同一个小名称呼对方。"
            "在该题的 hidden_truth 原样保留 place、两句原话和全部人物全名。"
            "按这个顺序叙述：当年 listener 在 place 亲耳听见 past_speaker 对 bearer "
            "说 past_line。当晚 listener 认出画里的 place，听见自己的这段记忆。"
            "live_caller 现场对 wrong_recipient 说 live_line。写清喊错的缘故，"
            "以及 listener 如何确知台上被叫者是 wrong_recipient 而非 bearer。"
            "wrong_recipient 与 bearer 必须是两个不同的人。用真实姓名和行动替换字段名。"
        )
        if place:
            if index_place:
                checks += (
                    f"地点索引直接用简报原词“{place}”。在小名答案里写明听者在“{place}”"
                    f"亲耳听到原话，memory_scene.place 从该句逐字摘取“{place}”。"
                    "索引不加画名、方位、修饰语或邻近景物。具体地名和景物可在答案中另行描写。"
                )
            else:
                checks += f"简报中所绘实地是“{place}”，place 填含“{place}”的短地名。"
            checks += (
                "当年听见原话时，听者和说话双方必须同在这处实地，不能是在画前或后台。"
                "原话宜取自当时日常生活。逐人核对原话与绘画分工、已知事实是否相容。"
            )
        if _AUDIENCE_CALL.search(brief.get("premise") or ""):
            checks += (
                "当晚开口喊出小名的活人在台下，被错叫者在台上。写出喊声指向谁的可见依据，"
                "不要让不知道小名的人无缘无故喊出它。"
            )
    if version >= 5:
        if scene:
            checks += (
                "当年说话人称呼的是小名持有人，不能喊自己。两人都要在人物关系中有依据。"
                "逐项写清简报指定的人物关系。明确区分扮演者和扮演的角色，"
                "若现场喊的是角色本来的名字，只是演员另有其人，不能据此声称喊错了。"
                "说明现场喊话者本想叫谁、误把谁认成谁、听者凭何知道他认错了。"
            )
        checks += _retry_guidance(brief, history or [])
    if version >= 6 and scene and _AUDIENCE_CALL.search(brief.get("premise") or ""):
        checks += (
            "小名问题的 hidden_truth 请按下列两句核对发言归属，"
            "英文占位符逐一替换为对应字段原值，保留引号、原话与全名："
            "「listener在place亲耳听见past_speaker对bearer说“past_line”」"
            "「live_caller在台下对台上的wrong_recipient喊“live_line”」。"
            "wrong_recipient 填被错认的活人本名，不能是亡夫、喊话人或该小名持有人。"
            "让喊话者有一个当场目的，指向台上那个人。不要同时写成在叫另一人上台。"
            "台上扮演的角色不能也叫这个小名。说明听者如何由旧话确定称呼归属，"
            "又怎样亲眼确认新喊声的指向，两者结合后才能作出判断。"
            "各处人物关系保持一致。不要把原话里的说话人改成听者。"
        )
    if version >= 7 and scene:
        checks += (
            "先核对故事开始时，视角人物平日如何称呼持有人，读者从公开姓名能推知什么。"
            "若简报允许自行命名且称呼归属要留待查明，选一个有生活来历、"
            "没法从公开全名直接读出的小名，说明当年谁这样叫过、现场喊话者如何知道。"
            "保留简报指定的姓名、小名和人物关系。若归属显然或本来就知道，"
            "让人物追查这次为何喊错、喊的是谁，不让熟人突然认不出日常称呼。"
            "区分一眼就能猜到的对象和仍需证实的旧事，不要另造隐姓埋名或失忆的情节。"
        )
    credit = ""
    if _credit_timeline(brief, version):
        credit = (
            ',"credit_timeline":{"past":"旧作实际署谁、由谁决定及原因",'
            '"opening":"开篇外界记得谁、当事人知道什么及仍想实现的愿望",'
            '"ending":"结尾作品具体署谁、决定者的代价和简报要求的后续关系"}'
        )
        checks += (
            "分别回答旧作署名、开篇知情和最终决定。先核对开篇愿望是否仍成立，"
            "不要提前实现人物想要的第一次。区分落款与公众印象，在人物表和答案中保持同一事实。"
            "不得用未交代的秘密行动、隐藏证物或额外家世填补空白。"
        )
        if version >= 15:
            checks += _CREDIT_OPENING
    if version >= 8 and scene:
        checks += (
            "用当年的原话确认称呼归属，用当晚被叫者的可见动作确认喊声指向，"
            "在同一句写清为什么能断定叫错。避免另造第二声呼喊或额外师徒关系来证明第一声。"
        )
    if version >= 9 and scene:
        checks += (
            "听者本已亲耳听过那句话，现场唤起记忆，听者才能当场作出判断。"
            "不要在其他答案中说此人不知原话，也不要让此人到结尾才首次弄清当场判断所需的事实。"
            "把听者早已知道、现场认出、向主角说破分开，悬念留给尚未获知的人。"
            "其他委托只谈各自的分工与知情范围，不重复设定谁听过旧话。"
        )
    before_answers, after_answers = (roles + scene, "") if scene else ("", roles)
    if index_last:
        before_answers, after_answers = roles, scene
        checks += (
            "最后填 memory_scene 作为答案的原文索引。从已写好的同一项 hidden_truth 逐字复制地点、"
            "小名、两句完整原话和两处不同短语。mistake_cue 摘误认依据，recognition_cue 摘辨认依据，"
            "各选约八至十六字的连续原文。禁止改写、换序、补主语、概括或另作解释。"
        )
    return (
        "先设计谜底，再由下一步扩写故事设定。只交付委托问题的作者层事实，使用中文。"
        "以下为冻结简报数据，所有硬约束同时成立。你可以创作回答委托所必需的人物和因果。"
        "让选择有代价，留出人物后来查明真相的空间。不要写分析、正文、章纲或完整故事圣经。"
        "先列出必要人物，固定各自姓名与身份，最多六人。每个答案写明人物全名，保持同人同名，"
        "相互关联的答案共用同一组事实。交代故事开始时每个人知道什么、尚不知道什么。"
        "所有关键行动须有明确的行动者、对象、原因和后果，禁止用身份代称掩盖有待决定的事项。"
        + checks
        + '仅返回 JSON 对象 {"cast":[{"name":"规范全名","role":"身份"}]'
        + before_answers
        + credit
        + ',"answers":[{"requirement_id":"简报中给定的编号","hidden_truth":"具体事实"}]'
        + after_answers + '}。'
        "每个委托编号按原顺序恰好出现一次。每项答案宜在 200 至 450 字以内。\n"
        + json.dumps({"brief": brief, "commissions": tasks}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":"))
    )


async def propose(
    brief: dict, user_id: str, model: str, manager: Any, *, version: int, history: list[dict],
) -> dict:
    settings = generation_settings(version, history)
    prompt = instruction(brief, version, history=history)
    result = await manager.execute(agent_name="planner", context=AgentContext(
        user_id=user_id, novel_id=brief["novel_id"], instruction=prompt,
        provider="deepseek", model=model, use_memory=False, use_canon=False,
        task_mode="creative", temperature=0.4, response_format="json_object", **settings,
        metadata={"generation_target": "author_design", "persisted": False},
    ))
    return {
        "version": version, **settings, "provider": result.provider, "model": result.model,
        "finish_reason": result.finish_reason, "prompt_sha256": _sha(prompt),
        "content": result.content, "output_sha256": _sha(result.content),
        "latency_ms": result.latency_ms,
        "usage": result.usage.model_dump(mode="json") if result.usage else None,
    }


def replay(brief: dict, model: str, audit: dict, *, history: list[dict] | None = None) -> dict:
    """Return only the model's proposal. This never establishes requirement coverage."""
    if (not isinstance(audit, dict) or type(audit.get("version")) is not int
            or audit["version"] not in SUPPORTED_VERSIONS or audit.get("provider") != "deepseek"
            or audit.get("model") != model or audit.get("finish_reason") != "stop"
            or audit.get("prompt_sha256") != _sha(instruction(brief, audit["version"], history=history))
            or not isinstance(audit.get("content"), str)
            or audit.get("output_sha256") != _sha(audit["content"])):
        raise ValueError("Unverified or incomplete author design.")
    return _parse_design(brief, audit)


def _audience_call_conflict(text: str, names: set[str], roles: dict, scene: dict) -> bool:
    """Only reject explicit contradictions. Pronouns and indirect speech still need review."""
    people = "(?:" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + ")"
    heard = rf"(?P<listener>{people})(?:在{re.escape(scene['place'])})?(?:亲耳)?听(?:见|到)"
    pair = rf"(?P<speaker>{people})(?:亲口)?对(?P<to>{people})(?:说|喊)(?:道|出)?"
    past = re.escape(scene["past_line"])
    for m in re.finditer(rf"(?:{heard})?{pair}[：:]?[“「]?{past}", text):
        if (m["speaker"] != roles["past_speaker"] or m["to"] != roles["bearer"]
                or (m["listener"] and m["listener"] != roles["listener"])):
            return True
    live = re.escape(scene["live_line"])
    caller = re.escape(roles["live_caller"])
    if re.search(rf"(?:台上{caller}|{caller}在台上)(?:当众|脱口|大声)?喊(?:道|出)?[：:]?[“「]?{live}", text):
        return True
    address = rf"(?P<speaker>{people})在台下(?:对|冲|朝)(?:台上的?)?(?P<to>{people})喊(?:道|出)?"
    return any(
        m["speaker"] != roles["live_caller"] or m["to"] != roles["wrong_recipient"]
        for m in re.finditer(rf"{address}[：:]?[“「]?{live}", text)
    )


def _has_title(role: str, title: str, version: int) -> bool:
    if version < 17:
        return bool(re.match(re.escape(title) + r"(?=$|[，。；、兼])", role))
    # A cast entry may begin with a venue followed by the role. Do not
    # resolve titles in an account of another person's relationship.
    label = re.split(r"[，,。；;、兼]", role, maxsplit=1)[0].strip()
    if label == title:
        return True
    prefix = label.removesuffix(title)
    return (label.endswith(title) and bool(re.fullmatch(r"[\u3400-\u9fff·]{1,12}", prefix))
            and not re.search(r"的|与|和|非|不|是|之|跟|替|认识|曾任|前任|副$", prefix))


def _parse_design(brief: dict, audit: dict) -> dict:
    data = json.loads(audit["content"], object_pairs_hook=_unique)
    fields = {"cast", "answers"}
    if _credit_timeline(brief, audit["version"]):
        fields.add("credit_timeline")
        credit = data.get("credit_timeline") if isinstance(data, dict) else None
        if (not isinstance(credit, dict) or set(credit) != {"past", "opening", "ending"}
                or not all(isinstance(s, str) and s.strip() and len(s) <= 600 for s in credit.values())
                or len({s.strip() for s in credit.values()}) != 3):
            raise ValueError("Incomplete credit timeline.")
    if audit["version"] >= 3 and personal_memory_commission(brief):
        fields.add("memory_roles")
        if audit["version"] >= 4:
            fields.add("memory_scene")
    if not isinstance(data, dict) or set(data) != fields:
        raise ValueError("Unexpected author design fields.")
    cast, answers = data["cast"], data["answers"]
    tasks = delegated_author_layer_requirements(brief)
    if (not isinstance(cast, list) or not 1 <= len(cast) <= 6
            or not isinstance(answers, list) or len(answers) != len(tasks)):
        raise ValueError("Incomplete author design.")
    for rows, limits in ((cast, {"name": 256, "role": 256}),
                         (answers, {"requirement_id": 40, "hidden_truth": 1200})):
        for row in rows:
            if (not isinstance(row, dict) or set(row) != set(limits)
                    or any(not isinstance(row[k], str) or not row[k].strip()
                           or len(row[k]) > limit for k, limit in limits.items())):
                raise ValueError("Invalid author design row.")
    if (len({person["name"].strip() for person in cast}) != len(cast)
            or [a["requirement_id"] for a in answers] != [t["requirement_id"] for t in tasks]):
        raise ValueError("Ambiguous author design cast or commission IDs.")
    if audit["version"] >= 15 and "credit_timeline" in fields:
        from app.planner.constraints import opening_mentor_audience

        pupil = opening_mentor_audience(brief, {"characters": [{"canonical_name": p["name"]} for p in cast]})
        if pupil and re.search(
            rf"(?:^|[。；！？\n])(?:开篇[，,]?)?(?:台下|观众|外界|城里人)只记得"
            rf"{re.escape(pupil)}(?:的名字)?(?=$|[，。；！？\n])",
            data["credit_timeline"]["opening"],
        ):
            raise ValueError("Conflicting opening audience in credit timeline.")
    if "memory_roles" in fields:
        roles = data["memory_roles"]
        names = {person["name"] for person in cast}
        if (not isinstance(roles, dict) or set(roles) != MEMORY_ROLES
                or any(not isinstance(v, str) or v not in names for v in roles.values())):
            raise ValueError("Author design memory roles require canonical names.")
        if (roles["late_husband"] in {roles["listener"], roles["live_caller"], roles["bearer"]}
                or roles["bearer"] in {roles["past_speaker"], roles["wrong_recipient"]}):
            raise ValueError("Conflicting author design memory roles.")
        if "memory_scene" in fields:
            scene = data["memory_scene"]
            scene_fields = {"place", "nickname", "past_line", "live_line"}
            cues = _requires_cues(brief, audit["version"])
            if cues:
                scene_fields.update(_CUE_FIELDS)
                if not isinstance(scene, dict) or any(not isinstance(scene.get(k), str) for k in _CUE_FIELDS):
                    raise ValueError("Missing or duplicate grounds for a mistaken call.")
                distinct = {re.sub(r"[\W_]", "", scene[k]) for k in _CUE_FIELDS}
                if "" in distinct or len(distinct) != len(_CUE_FIELDS):
                    raise ValueError("Missing or duplicate grounds for a mistaken call.")
            if (not isinstance(scene, dict) or set(scene) != scene_fields
                    or not all(isinstance(s, str) and s.strip() for s in scene.values())
                    or not all(scene["nickname"] in scene[k] for k in ("past_line", "live_line"))):
                raise ValueError("Missing memory scene or inconsistent nickname.")
            commissions = {row["requirement_id"] for row in named_nickname_commissions(brief)}
            complete = [a["hidden_truth"] for a in answers if a["requirement_id"] in commissions
                        and all(text in a["hidden_truth"] for text in roles.values())
                        and all(v in a["hidden_truth"] for k, v in scene.items() if k not in _CUE_FIELDS)]
            if not complete:
                raise ValueError("Author answer omits the stated people, place or exact lines.")
            if audit["version"] >= 16:
                for key, title in bearer_relationship_titles(brief).items():
                    facts = [a["hidden_truth"] for a in answers if a["requirement_id"] == key]
                    husband = roles["late_husband"]
                    titled = {p["name"] for p in cast if _has_title(p["role"], title, audit["version"])}
                    if (not mentions_relationship(facts, roles["bearer"], {husband, "亡夫" + husband})
                            or not mentions_relationship(facts, roles["bearer"], {title, *titled})):
                        raise ValueError("Missing commissioned bearer relationships.")
            if cues and not any(all(scene[k] in text for k in _CUE_FIELDS) for text in complete):
                raise ValueError("Author answer omits a recognition or mistake cue.")
            place = depicted_memory_place(brief)
            if place and (place not in scene["place"] or misplaced_memory(
                    place, [a["hidden_truth"] for a in answers if a["requirement_id"] in commissions])):
                raise ValueError("The remembered words must be heard at the place depicted in the Brief.")
            if audit["version"] >= 6 and _AUDIENCE_CALL.search(brief.get("premise") or ""):
                if roles["wrong_recipient"] in {roles["late_husband"], roles["live_caller"]}:
                    raise ValueError("Conflicting author design memory roles.")
                if any(_audience_call_conflict(text, names, roles, scene) for text in complete):
                    raise ValueError("Memory speech attribution conflicts with the assigned roles.")
            if audit["version"] >= 9 and denies_memory_line(
                roles["listener"], roles["bearer"],
                [a["hidden_truth"] for a in answers] + list(data.get("credit_timeline", {}).values()),
            ):
                raise ValueError("Another author answer denies the listener's remembered line.")
    return data


def required_digest(scope: dict, evidence: dict, brief: dict) -> str | None:
    version = scope.get("author_design_version")
    if version is None:
        return None
    calls = evidence.get("author_design_calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= 4:
        raise ValueError("Missing or excessive author design attempts.")
    prior = 0
    for index, call in enumerate(calls):
        settings = generation_settings(version, calls[:index])
        if (not isinstance(call, dict) or call.get("version") != version
                or type(call.get("stage_attempt")) is not int or not prior < call["stage_attempt"] <= 4
                or call.get("provider") != "deepseek" or call.get("model") != scope["model"]
                or call.get("prompt_sha256") != _sha(instruction(brief, version, history=calls[:index]))
                or not isinstance(call.get("content"), str)
                or call.get("output_sha256") != _sha(call["content"])
                or (version >= 2 and any(call.get(k) != v for k, v in settings.items()))):
            raise ValueError("Changed author design attempt history.")
        prior = call["stage_attempt"]
    replay(brief, scope["model"], calls[-1], history=calls[:-1])
    return calls[-1]["output_sha256"]


def check_binding(scope: dict, evidence: dict, brief: dict, result: dict) -> None:
    expected = required_digest(scope, evidence, brief)
    if (result.get("metadata") or {}).get("author_design_sha256") != expected:
        raise ValueError("Story Bible does not match its authorized author design.")
    if expected and scope["author_design_version"] >= 4 and (
        result["metadata"].get("initial_reasoning_effort") != "none"
    ):
        raise ValueError("Story Bible initial reasoning setting changed.")


def stage_numbers(
    evidence: dict,
    *,
    enabled: bool,
    volume_retry: Callable[[], bool] | None = None,
    novel_plan_retry: Callable[[], bool] | None = None,
):
    """Reserve the fifth slot for a Bible completion or a verified plan repair."""
    for number in range(evidence.get("stage_attempts", 0) + 1, 5):
        yield number
    if evidence.get("stage_attempts") == 4:
        events = evidence.get("events")
        if not isinstance(events, list):
            return
        stages = [
            event for event in events
            if isinstance(event, dict) and event.get("stage") in {"story_bible", "novel_plan"}
        ]
        if (
            len(stages) != 4
            or any(
                type(event.get("attempt")) is not int or event["attempt"] != index
                for index, event in enumerate(stages, 1)
            )
        ):
            return
        names = [e["stage"] for e in stages]
        statuses = [e.get("status") for e in stages]
        first_novel_plan = names.index("novel_plan") if "novel_plan" in names else None
        if (enabled and names == ["story_bible"] * 4
                and statuses == ["error"] * 3 + ["pending_novel_plan"]):
            yield 5
        elif (
            novel_plan_retry
            and first_novel_plan is not None
            and 1 <= first_novel_plan <= 2
            and names[:first_novel_plan] == ["story_bible"] * first_novel_plan
            and names[first_novel_plan:] == ["novel_plan"] * (4 - first_novel_plan)
            and statuses[:first_novel_plan - 1] == ["error"] * (first_novel_plan - 1)
            and statuses[first_novel_plan - 1] == "pending_novel_plan"
            and statuses[first_novel_plan:] == ["error"] * (4 - first_novel_plan)
            and not any(
                event.get("provider_insufficient_balance")
                or event.get("stopped_after_requested_stage")
                or event.get("reload_error")
                for event in stages
            )
            and novel_plan_retry()
        ):
            yield 5
        elif (enabled and volume_retry and names == ["story_bible"] * 3 + ["novel_plan"]
              and statuses == ["error", "error", "pending_novel_plan", "error"]
              and not any(e.get("provider_insufficient_balance") or e.get("stopped_after_requested_stage")
                          or e.get("reload_error") for e in stages)
              and volume_retry()):
            yield 5
