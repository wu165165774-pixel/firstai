from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.config.settings import get_settings
from app.llm.providers.deepseek import DeepSeekProvider
from app.llm.providers.openai_cloud import OpenAIProvider

from .book_briefs import build_fixed_book_brief
from .fixtures import SUPPORTED_FIXTURE_PROFILES, build_scenarios
from .schemas import (
    BenchmarkReport,
    HumanRating,
    SUPPORTED_BOOK_BRIEF_PROFILES,
)
from .service import BenchmarkService, ChatProviderAdapter


SUPPORTED_BENCHMARK_PROVIDERS = ("deepseek", "openai")


def _require_deepseek_model(model: str, *, provider_name: str) -> str:
    from app.llm.policy import is_deepseek_model

    if not is_deepseek_model(model):
        raise ValueError(
            "NovelForge project-iteration benchmarks only allow DeepSeek models; "
            f"provider={provider_name}, model={model!r}"
        )
    return model


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run NovelForge's read-only chapter quality benchmark."
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=[item.scenario_id for item in build_scenarios()],
        help="Scenario to run; repeat for multiple scenarios (default: all).",
    )
    parser.add_argument(
        "--fixture-profile",
        choices=list(SUPPORTED_FIXTURE_PROFILES),
        default=None,
        help="Fixture topic profile for cross-topic quality checks.",
    )
    parser.add_argument(
        "--book-brief-profile",
        choices=list(SUPPORTED_BOOK_BRIEF_PROFILES),
        default=None,
        help="Export a fixed R8 Book Brief offline without calling a provider.",
    )
    parser.add_argument(
        "--book-brief-output",
        type=Path,
        default=None,
        help="Optional output path for a fixed Book Brief artifact.",
    )
    parser.add_argument(
        "--provider",
        choices=list(SUPPORTED_BENCHMARK_PROVIDERS),
        default=None,
        help="Runtime provider (default: deepseek).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Optional model override for the selected provider.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON artifact path. This is not domain persistence.",
    )
    parser.add_argument(
        "--ratings",
        type=Path,
        default=None,
        help="Optional JSON object mapping sample_id to human rating fields.",
    )
    parser.add_argument(
        "--merge-report",
        type=Path,
        default=None,
        help="Merge ratings into an existing benchmark report without calling a provider.",
    )
    parser.add_argument(
        "--blind-output",
        type=Path,
        default=None,
        help="Write a machine-score-free offline human review packet.",
    )
    parser.add_argument(
        "--blind-from-report",
        type=Path,
        default=None,
        help="Export a blind packet from an existing report without calling a provider.",
    )
    return parser


def _load_ratings(path: Path) -> dict[str, HumanRating]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("ratings JSON must be an object keyed by sample_id")
    return {
        str(sample_id): HumanRating.model_validate(value)
        for sample_id, value in payload.items()
    }


def _write_json(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation preserves historical reports, including when another
    # process creates the destination after the CLI's preflight check.
    with path.open("x", encoding="utf-8") as output:
        output.write(payload + "\n")


def _merge_existing_report(args: argparse.Namespace) -> dict:
    if args.ratings is None:
        raise ValueError("--merge-report requires --ratings")
    report = BenchmarkReport.model_validate_json(
        args.merge_report.read_text(encoding="utf-8")
    )
    ratings = _load_ratings(args.ratings)
    known_ids = {sample.sample_id for sample in report.samples}
    unknown_ids = sorted(set(ratings) - known_ids)
    if unknown_ids:
        raise ValueError(f"ratings contain unknown sample_id values: {', '.join(unknown_ids)}")
    merged = report.with_human_ratings(ratings)
    encoded = merged.model_dump_json(indent=2)
    if args.output:
        _write_json(args.output, encoded)
    return json.loads(encoded)


def _blind_from_existing_report(args: argparse.Namespace) -> dict:
    if args.blind_output is None:
        raise ValueError("--blind-from-report requires --blind-output")
    report = BenchmarkReport.model_validate_json(
        args.blind_from_report.read_text(encoding="utf-8")
    )
    encoded = report.to_blind_review_packet().model_dump_json(indent=2)
    _write_json(args.blind_output, encoded)
    return json.loads(encoded)


def _export_fixed_book_brief(args: argparse.Namespace) -> dict:
    fixture = build_fixed_book_brief(args.book_brief_profile)
    encoded = fixture.model_dump_json(indent=2)
    if args.book_brief_output:
        _write_json(args.book_brief_output, encoded)
    return json.loads(encoded)


def _validate_cli_args(args: argparse.Namespace) -> None:
    book_brief_profile = getattr(args, "book_brief_profile", None)
    book_brief_output = getattr(args, "book_brief_output", None)
    if book_brief_output and not book_brief_profile:
        raise ValueError("--book-brief-output requires --book-brief-profile")
    if book_brief_profile:
        conflicting = (
            (getattr(args, "scenario", None), "--scenario"),
            (getattr(args, "fixture_profile", None), "--fixture-profile"),
            (getattr(args, "provider", None), "--provider"),
            (getattr(args, "model", None), "--model"),
            (getattr(args, "output", None), "--output"),
            (getattr(args, "ratings", None), "--ratings"),
            (getattr(args, "merge_report", None), "--merge-report"),
            (getattr(args, "blind_output", None), "--blind-output"),
            (
                getattr(args, "blind_from_report", None),
                "--blind-from-report",
            ),
        )
        for value, flag in conflicting:
            if value:
                raise ValueError(
                    f"--book-brief-profile cannot be combined with {flag}"
                )
    if args.blind_from_report and args.merge_report:
        raise ValueError("--blind-from-report cannot be combined with --merge-report")
    if args.blind_from_report and args.ratings:
        raise ValueError("--blind-from-report cannot be combined with --ratings")
    if args.blind_from_report and args.output:
        raise ValueError("--blind-from-report uses --blind-output, not --output")
    if args.merge_report and args.blind_output:
        raise ValueError("--merge-report cannot be combined with --blind-output")
    destinations = [
        path.resolve()
        for path in (
            getattr(args, "output", None),
            getattr(args, "blind_output", None),
            book_brief_output,
        )
        if path is not None
    ]
    if len(destinations) != len(set(destinations)):
        raise ValueError("output paths must be distinct")
    for path in destinations:
        if path.exists():
            raise ValueError("output already exists; choose a new artifact path")


def _build_chat_provider(
    provider_name: str | None,
    model_override: str | None,
) -> ChatProviderAdapter:
    settings = get_settings()
    selected = provider_name or "deepseek"
    if selected == "deepseek":
        model = _require_deepseek_model(
            model_override or settings.deepseek_model,
            provider_name=selected,
        )
        return ChatProviderAdapter(DeepSeekProvider(), model)
    if selected == "openai":
        model = _require_deepseek_model(
            model_override or settings.openai_model,
            provider_name=selected,
        )
        return ChatProviderAdapter(OpenAIProvider(), model)
    raise ValueError(f"unsupported benchmark provider: {selected}")


async def _run(args: argparse.Namespace) -> dict:
    provider = _build_chat_provider(args.provider, args.model)
    ratings: dict[str, HumanRating] = _load_ratings(args.ratings) if args.ratings else {}
    scenarios = build_scenarios(args.fixture_profile or "mystery")
    if args.scenario:
        selected = [item for item in scenarios if item.scenario_id in args.scenario]
    else:
        selected = scenarios
    report = await BenchmarkService(provider).run(selected, human_ratings=ratings)
    encoded = report.model_dump_json(indent=2)
    if args.output:
        _write_json(args.output, encoded)
    if args.blind_output:
        _write_json(args.blind_output, report.to_blind_review_packet().model_dump_json(indent=2))
    return json.loads(encoded)


def main() -> int:
    args = _parser().parse_args()
    try:
        _validate_cli_args(args)
        if args.book_brief_profile:
            payload = _export_fixed_book_brief(args)
        elif args.blind_from_report:
            payload = _blind_from_existing_report(args)
        elif args.merge_report:
            payload = _merge_existing_report(args)
        else:
            payload = asyncio.run(_run(args))
    except Exception as exc:  # pragma: no cover - CLI boundary
        print(f"benchmark failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
