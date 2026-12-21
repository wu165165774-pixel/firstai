import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from scripts.r8_edition_plan_preview import (
    _check_citations, _check_excerpts, _check_prefix, _check_sources, _impact, _load, _plan_binding,
)


def test_file_hash_and_duplicate_keys_are_checked(tmp_path: Path):
    path = tmp_path / "proposal.json"
    path.write_bytes(b'{"data":{"number":1,"number":2}}')
    with pytest.raises(ValueError, match="SHA-256"):
        _load(path, "0" * 64)
    with pytest.raises(ValueError, match="Duplicate"):
        _load(path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_only_whole_unaccepted_suffix_with_no_gaps_is_previewed():
    steps = [NS(sequence_no=i, chapter_number=i, accepted_revision=3 if i == 1 else None)
             for i in range(1, 4)]
    detail = NS(current_sequence_no=2, steps=steps)
    records = [{"sequence_no": 1}]
    _check_prefix(detail, records, steps[1:])
    for changes in (steps, steps[2:], steps[1:2], steps[:0], steps[:0:-1], [steps[1]] * 2):
        with pytest.raises(ValueError, match="unaccepted"):
            _check_prefix(detail, records, changes)
    steps[2].accepted_revision = 1
    with pytest.raises(ValueError, match="unaccepted"):
        _check_prefix(detail, records, steps[1:])


def test_excerpts_match_original_nonempty_paragraphs():
    body = "旧记录。\n\n第二项。"
    storage = NS(get_run=lambda _: {"latest_content": body})
    records = [dict(chapter_number=1, workflow_run_id="w", content_sha256=hashlib.sha256(body.encode()).hexdigest())]
    excerpt = dict(chapter=1, paragraph=2, text="第二项。")
    _check_excerpts([excerpt], records, storage)
    for changes in ({"chapter": 2}, {"paragraph": True}, {"paragraph": 0}, {"paragraph": 3}, {"text": "改写"}):
        with pytest.raises(ValueError):
            _check_excerpts([{**excerpt, **changes}], records, storage)
    records[0]["content_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="hash"):
        _check_excerpts([excerpt], records, storage)


def test_explicit_paragraphs_must_be_accepted_and_within_the_plan_sources():
    plan = NS(chapter_number=4, continuity_dependencies=["第1章第2段", "第3章"],
              scene_beats=[NS(summary="核对第3章第9段")])
    evidence = [{"chapter": 1, "paragraph": 2}, {"chapter": 3, "paragraph": 9}]
    _check_citations([plan], evidence)
    with pytest.raises(ValueError, match="3.9"):
        _check_citations([plan], evidence[:1])
    plan.continuity_dependencies.pop()
    with pytest.raises(ValueError, match="3.9"):
        _check_citations([plan], evidence)


def test_changed_revisions_never_reset_attempts_or_silently_drop_dependencies():
    plan = NS(chapter_number=10, chapter_plan_id="p", revision=4, arc_id="a", source_story_arc_revision=1,
              is_stale=False, continuity_dependencies=["第2、3章"], model_dump=lambda **_: {"revision": 4})
    step = NS(sequence_no=10, chapter_number=10, chapter_plan_id="p", chapter_plan_revision=4,
              arc_id="a", arc_revision=1)
    assert _plan_binding(step, plan)["chapter_plan_revision"] == 4
    plan.revision += 1
    with pytest.raises(ValueError, match="no longer matches"):
        _plan_binding(step, plan)
    ledger = [dict(chapter_number=10, workflow_run_id="a", budget_attempts=3),
              dict(chapter_number=10, workflow_run_id="b", provider_insufficient_balance=True),
              dict(chapter_number=10, workflow_run_id="c", budget_attempts=2)]
    proposed = NS(continuity_dependencies=["第3至4章"], model_dump=lambda **_: {"chapter_number": 10})
    report = _impact(plan, proposed, ledger, 3)
    assert report["charged_attempts"] == 5 and report["ordinary_remaining"] == 0
    assert report["prior_workflows"] == ["a", "b", "c"]
    assert report["omitted_sources"] == [2] and report["added_sources"] == [4]


def test_replay_original_plans_and_exact_model_fields():
    binding = dict(novel_id="novel", blueprint_id="book", compilation_revision=1)
    model = dict(provider="deepseek", model="deepseek-flash")
    original = dict(chapter_number=8, summary="旧摘要", continuity_dependencies=[])
    proposed = dict(chapter_number=8, summary="新摘要", continuity_dependencies=["第5章原记录。"])
    key = "8.continuity_dependencies.0"
    package = dict(**binding, **model, terminal_sha256="t", accepted_prefix=[], candidates=[proposed],
                   field_sources={"8.summary": "reply", key: "reply"},
                   source_keys={key: "reference"}, excluded_prompt_suffixes={key: "按章列出。"})
    raw = dict(accepted=False, persisted=False)
    plan = dict(**binding, **raw, source_terminal_sha256="t", source_accepted_sha256=[],
                result=dict(**model, finish_reason="stop", persisted=False, target="chapter_plan", candidate=original))
    reply = dict(**raw, request={"messages": [{"content": "按章列出。"}]},
                 reply=dict(**model, finish_reason="stop", content=json.dumps(
                     {"8.summary": "新摘要", "reference": "第5章原记录。按章列出。"})))
    sources = dict(plan=plan, reply=reply)
    _check_sources(package, sources)
    assert not original["continuity_dependencies"]
    for repeated in ("新摘要", "第5章原记录。", json.dumps({"reference": "第5章原记录。"})):
        files = deepcopy(sources)
        files["reply"]["request"]["messages"].append({"content": repeated})
        with pytest.raises(ValueError, match="copies the revision prompt"):
            _check_sources(package, files)
    missing = deepcopy(sources)
    del missing["reply"]["request"]
    with pytest.raises(ValueError, match="Missing original revision prompt"):
        _check_sources(package, missing)
    for error in ("claimed", "changed", "unknown", "duplicate", "negative", "echo"):
        altered = deepcopy(package)
        files = deepcopy(sources)
        if error == "claimed":
            files["reply"]["accepted"] = True
        elif error == "changed":
            altered["candidates"][0]["summary"] = "未获支持的摘要"
        elif error == "unknown":
            files["reply"]["reply"]["model"] = "unknown"
        elif error == "duplicate":
            files["reply"]["reply"]["content"] = '{"a":0,"a":1}'
        elif error == "negative":
            altered["field_sources"]["8.continuity_dependencies.-1"] = "reply"
        else:
            files["reply"]["request"]["messages"] = []
        with pytest.raises(ValueError):
            _check_sources(altered, files)
