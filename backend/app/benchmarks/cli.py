from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.config.settings import get_settings
from app.llm.providers.qwen_local import QwenLocalProvider

from .fixtures import build_scenarios
from .schemas import BenchmarkReport, HumanRating
from .service import BenchmarkService, ChatProviderAdapter


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run NovelForge's read-only Qwen chapter quality benchmark."
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=[item.scenario_id for item in build_scenarios()],
        help="Scenario to run; repeat for multiple scenarios (default: all).",
    )
    parser.add_argument(
        "--fixture-profile",
        choices=["mystery", "romance"],
        default="mystery",
        help="Fixture topic profile; romance is opt-in for cross-topic checks.",
    )
    parser.add_argument("--model", default=None, help="Qwen model override.")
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
    path.write_text(payload + "\n", encoding="utf-8")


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


def _validate_cli_args(args: argparse.Namespace) -> None:
    if args.blind_from_report and args.merge_report:
        raise ValueError("--blind-from-report cannot be combined with --merge-report")
    if args.blind_from_report and args.ratings:
        raise ValueError("--blind-from-report cannot be combined with --ratings")
    if args.blind_from_report and args.output:
        raise ValueError("--blind-from-report uses --blind-output, not --output")
    if args.merge_report and args.blind_output:
        raise ValueError("--merge-report cannot be combined with --blind-output")


async def _run(args: argparse.Namespace) -> dict:
    settings = get_settings()
    model = args.model or settings.qwen_model
    provider = ChatProviderAdapter(QwenLocalProvider(model=model), model)
    ratings: dict[str, HumanRating] = _load_ratings(args.ratings) if args.ratings else {}
    scenarios = build_scenarios(args.fixture_profile)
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
        if args.blind_from_report:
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
