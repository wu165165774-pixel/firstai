"""Re-review frozen benchmark prose; never regenerate or accept a chapter."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from app.benchmarks.cli import (
    _build_chat_provider,
    _require_deepseek_model,
    _write_json,
)
from app.benchmarks.fixtures import build_chapter_fixture
from app.benchmarks.schemas import BenchmarkReport
from app.benchmarks.service import BenchmarkService, ChatProviderAdapter
from app.config.settings import get_settings
from app.llm.providers.deepseek import DeepSeekProvider
from app.llm.schemas import ChatResponse
from app.prose_contract import REVIEW_EVIDENCE_SCOPE_VERSION
from app.scene_engine import SceneContractValidator
from app.workflows.committee import ReviewCommittee


def recover_scenes(content: str, hashes: list[str]) -> list[str]:
    """Recover only exact, uniquely hash-matched scene boundaries."""
    paragraphs = content.split("\n\n")
    start = 0
    scenes = []
    for expected in hashes:
        matches = []
        for end in range(start + 1, len(paragraphs) + 1):
            body = "\n\n".join(paragraphs[start:end])
            if hashlib.sha256(body.encode("utf-8")).hexdigest() == expected:
                matches.append((end, body))
        if len(matches) != 1:
            raise ValueError("cannot uniquely recover scene from frozen content hash")
        start, body = matches[0]
        scenes.append(body)
    if start != len(paragraphs):
        raise ValueError("unmatched prose remains after scene recovery")
    return scenes


class RecordedReviewProvider:
    """Replay captured responses for offline gate evaluation, with no API client."""

    def __init__(self, artifact: dict) -> None:
        self.name = artifact["provider"]
        self.model = artifact["model"]
        self.responses = [ChatResponse.model_validate(item) for item in artifact["responses"]]
        if not 1 <= len(self.responses) <= BenchmarkService.MAX_REVIEW_EVIDENCE_ATTEMPTS:
            raise ValueError("recorded response count exceeds bounded recheck")

    async def complete(self, **kwargs) -> ChatResponse:
        if not self.responses:
            raise ValueError("no recorded response remains; refusing external fallback")
        return self.responses.pop(0)


async def recheck(
    source: Path, output: Path, profile: str, review_from: Path | None = None,
    *, provider_name: str = "deepseek", model_override: str | None = None,
) -> dict:
    if provider_name not in {"deepseek", "openai"}:
        raise ValueError("unsupported review provider")
    if review_from is not None and (provider_name != "deepseek" or model_override is not None):
        raise ValueError("offline replay cannot be combined with provider/model overrides")
    if output.exists() or output.resolve() in {
        path.resolve() for path in (source, review_from) if path is not None
    }:
        raise ValueError("output already exists or overlaps source")
    original = source.read_bytes()
    report = BenchmarkReport.model_validate_json(original)
    if len(report.samples) != 1:
        raise ValueError("recheck requires exactly one frozen benchmark sample")
    sample = report.samples[0]
    plan, scene_plan = build_chapter_fixture(sample.target_characters, profile)
    if BenchmarkService._fixture_digest(plan) != sample.fixture_digest:
        raise ValueError("fixture digest differs from frozen report")
    if [v.scene_id for v in sample.scene_validations] != [s.scene_id for s in scene_plan.scenes]:
        raise ValueError("scene validation coordinates differ from fixture")
    scenes = recover_scenes(sample.final_content, [v.content_hash for v in sample.scene_validations])
    validations = SceneContractValidator().validate_plan(scene_plan, scenes)
    recorded_bytes = review_from.read_bytes() if review_from else None
    if recorded_bytes is not None:
        recorded = json.loads(recorded_bytes)
        if (
            recorded.get("schema_version") != "benchmark_review_recheck_v1"
            or recorded.get("source_sha256") != hashlib.sha256(original).hexdigest()
            or recorded.get("content_sha256") != hashlib.sha256(sample.final_content.encode("utf-8")).hexdigest()
            or recorded.get("sample_id") != sample.sample_id
        ):
            raise ValueError("recorded review does not match frozen source and content")
        provider = RecordedReviewProvider(recorded)
        model = provider.model
        service = BenchmarkService(provider)
    elif provider_name == "deepseek":
        model = _require_deepseek_model(
            model_override or get_settings().deepseek_model,
            provider_name=provider_name,
        )
        provider = DeepSeekProvider()
        provider.client = provider.client.with_options(timeout=180, max_retries=0)
        service = BenchmarkService(ChatProviderAdapter(provider, model))
    else:
        adapter = _build_chat_provider(provider_name, model_override)
        provider = adapter._provider
        model = adapter.model
        if provider_name == "openai":
            provider.client = provider.client.with_options(timeout=180, max_retries=0)
        service = BenchmarkService(adapter)
    responses = []
    audits = []
    error = ""
    status = "review_required"
    review = None
    committee = None
    review_prompt = service._review_prompt(
        sample.final_content, plan.chapter_number, plan=plan,
        scene_plan=scene_plan, scene_contents=scenes,
    )
    try:
        review = await service._review_with_evidence_retry(
            stage="re_review",
            prompt=review_prompt,
            content=sample.final_content, chapter_number=plan.chapter_number,
            responses=responses, audits=audits,
        )
    except (ValueError, TypeError) as exc:
        status, error = "parse_error", str(exc)[:2000]
    except Exception as exc:
        status, error = "provider_error", str(exc)[:2000]
    finally:
        if recorded_bytes is None and hasattr(provider, "client"):
            await provider.client.close()
    if source.read_bytes() != original:
        raise ValueError("source changed during recheck")
    if review_from is not None and review_from.read_bytes() != recorded_bytes:
        raise ValueError("recorded review changed during replay")

    if review is not None:
        validation_records = [
            {
                "scene_id": item.scene_id,
                "retry_index": 0,
                "valid": item.valid,
                "violation_codes": item.violation_codes,
            }
            for item in validations
        ]
        deterministic_reasons = (
            service._scene_length_gate_reasons(scene_plan, scenes)
            + service._repetition_gate_reasons(scene_plan, scenes)
            + list(audits[-1].get("gate_reasons", []))
        )
        committee = ReviewCommittee.evaluate(
            review,
            scene_validations=validation_records,
            deterministic_gate_reasons=deterministic_reasons,
            minimum_overall_score=service._minimum_overall,
            minimum_dimension_score=service._minimum_dimension,
        )
        status = "pass" if committee.decision == "pass" else "review_required"
    review_required_reasons = []
    if committee is not None:
        review_required_reasons = list(dict.fromkeys(
            list(committee.hard_gate_failures)
            + list(committee.critic_failures)
            + [item.finding_id for item in committee.findings]
        ))
    artifact = {
        "schema_version": "benchmark_review_recheck_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": source.name,
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "sample_id": sample.sample_id,
        "content_sha256": hashlib.sha256(sample.final_content.encode("utf-8")).hexdigest(),
        "persisted": False, "writes_performed": False,
        "prose_regenerated": False, "original_scores_replaced": False,
        "status": status, "error": error,
        "provider": provider.name, "model": model,
        "offline_replay": recorded_bytes is not None,
        "new_provider_calls": 0 if recorded_bytes is not None else len(responses) + (status == "provider_error"),
        "review_from_sha256": hashlib.sha256(recorded_bytes).hexdigest() if recorded_bytes else None,
        "max_review_evidence_attempts": service.MAX_REVIEW_EVIDENCE_ATTEMPTS,
        "review_evidence_recheck_version": service.REVIEW_EVIDENCE_RECHECK_VERSION,
        "review_evidence_scope_version": REVIEW_EVIDENCE_SCOPE_VERSION,
        "review_prompt_sha256": hashlib.sha256(review_prompt.encode("utf-8")).hexdigest(),
        "original_quality_vector": sample.quality_vector.model_dump(mode="json") if sample.quality_vector else None,
        "review": review.model_dump(mode="json") if review else None,
        "committee_report": committee.model_dump(mode="json") if committee else None,
        "quality_vector": committee.quality_vector.model_dump(mode="json") if committee else None,
        "review_required_reasons": review_required_reasons,
        "review_audits": audits,
        "scene_validations": [item.model_dump(mode="json") for item in validations],
        "responses": [response.model_dump(mode="json") for response in responses],
    }
    _write_json(output, json.dumps(artifact, ensure_ascii=False, indent=2))
    return {"status": status, "output": str(output), "new_provider_calls": artifact["new_provider_calls"], "error": error}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=["mystery", "fantasy", "realism", "romance"], required=True)
    parser.add_argument("--review-from", type=Path, help="Replay captured review responses offline; never call a provider.")
    parser.add_argument("--provider", choices=["deepseek", "openai"], default="deepseek")
    parser.add_argument("--model", help="Optional model override for the selected review provider.")
    args = parser.parse_args()
    print(asyncio.run(recheck(
        args.source, args.output, args.profile, args.review_from,
        provider_name=args.provider, model_override=args.model,
    )))
