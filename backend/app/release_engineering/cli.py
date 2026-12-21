from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from app.release_engineering.service import (
    ReleaseEngineeringService,
    ReleaseValidationError,
)
from app.release_engineering.roadmap_readiness import RoadmapReadinessService


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="NovelForge release tooling")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate")
    validate.add_argument("--repo-root", default=".")
    validate.add_argument("--expected-version")
    validate.add_argument("--tag")
    validate.add_argument("--commit")
    package = subparsers.add_parser("package")
    package.add_argument("--repo-root", default=".")
    package.add_argument("--output-dir", required=True)
    package.add_argument("--expected-version")
    package.add_argument("--tag")
    package.add_argument("--commit")
    verify = subparsers.add_parser("verify")
    verify.add_argument("archive")
    assess = subparsers.add_parser("assess")
    assess.add_argument("--repo-root", default=".")
    assess.add_argument(
        "--operation",
        required=True,
        choices=("upgrade", "rollback"),
    )
    assess.add_argument("--other-version", required=True)
    assess.add_argument("--schema-version", required=True, type=int)
    readiness = subparsers.add_parser("go-no-go")
    readiness.add_argument("--repo-root", default=".")
    readiness.add_argument("--expected-version")
    readiness.add_argument("--tag")
    readiness.add_argument("--commit")
    promote_10e = subparsers.add_parser("promote-10e-acceptance")
    promote_10e.add_argument("--repo-root", default=".")
    promote_10e.add_argument("--source", required=True)
    roadmap_readiness = subparsers.add_parser("roadmap-go-no-go")
    roadmap_readiness.add_argument("--repo-root", default=".")
    roadmap_readiness.add_argument("--evidence-root", required=True)
    assemble = subparsers.add_parser("roadmap-assemble")
    assemble.add_argument("--repo-root", default=".")
    assemble.add_argument("--evidence-root", required=True)
    assemble.add_argument("--commit", required=True)
    assemble.add_argument("--book-run", required=True)
    assemble.add_argument("--drill-dir", required=True, help="Contains migration.json, rollback.json and result.json.")
    assemble.add_argument("--merged-review", help="Optional validated human feedback.")
    assemble.add_argument("--organizer-verification", help="Required with --merged-review.")
    assemble.add_argument("--release", default="release/acceptance.json")
    check_book = subparsers.add_parser("roadmap-check-book")
    check_book.add_argument("--repo-root", default=".")
    check_book.add_argument("--evidence-root", required=True)
    check_book.add_argument("--book-run", required=True)
    check_book.add_argument(
        "--continuity-audit", action="append",
        help="Replay a saved text-only DeepSeek review offline. Repeat for distinct responses.",
    )
    check_book.add_argument("--merged-review", help="Replay a returned full-book rating before organizer review.")
    roadmap_collect_release = subparsers.add_parser("roadmap-collect-release")
    roadmap_collect_release.add_argument("--repo-root", default=".")
    roadmap_collect_release.add_argument("--evidence-root", required=True)
    roadmap_collect_release.add_argument("--commit", required=True)
    roadmap_collect_release.add_argument("--ci-run-id", required=True, type=int)
    roadmap_collect_release.add_argument(
        "--release-run-id", required=True, type=int
    )
    return parser


def _collect_roadmap_release(args: argparse.Namespace) -> dict[str, object]:
    try:
        evidence_root = Path(args.evidence_root).resolve(strict=True)
    except OSError as exc:
        raise ReleaseValidationError("Isolated evidence root is unavailable.") from exc
    if not evidence_root.is_dir():
        raise ReleaseValidationError("Isolated evidence root is unavailable.")

    output_path = evidence_root / "release" / "acceptance.json"
    try:
        output_parent = output_path.parent.resolve()
        output_parent.relative_to(evidence_root)
    except (OSError, ValueError) as exc:
        raise ReleaseValidationError(
            "Release evidence output must remain under the isolated evidence root."
        ) from exc
    if output_path.exists():
        raise ReleaseValidationError(
            "Release evidence already exists; refusing to overwrite it."
        )

    evidence = RoadmapReadinessService(
        args.repo_root,
        evidence_root,
    ).collect_release_acceptance(
        source_commit=args.commit,
        ci_run_id=args.ci_run_id,
        release_run_id=args.release_run_id,
    )
    try:
        output_parent.mkdir(parents=True, exist_ok=True)
        output_parent.resolve().relative_to(evidence_root)
        encoded = (json.dumps(evidence, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        with output_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
    except FileExistsError as exc:
        raise ReleaseValidationError(
            "Release evidence already exists; refusing to overwrite it."
        ) from exc
    except (OSError, ValueError) as exc:
        raise ReleaseValidationError(
            "Release acceptance evidence could not be written under the evidence root."
        ) from exc

    return {
        "result": "collected",
        "path": "release/acceptance.json",
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "version": evidence["version"],
        "hosted_assets": len(evidence["hosted_assets"]),
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "verify":
            result = ReleaseEngineeringService.verify(args.archive)
        else:
            service = ReleaseEngineeringService(args.repo_root)
            if args.command == "validate":
                result = service.validate(
                    expected_version=args.expected_version,
                    tag=args.tag,
                    commit=args.commit,
                )
            elif args.command == "assess":
                result = service.assess_compatibility(
                    operation=args.operation,
                    other_version=args.other_version,
                    schema_version=args.schema_version,
                )
            elif args.command == "go-no-go":
                result = service.go_no_go(
                    expected_version=args.expected_version,
                    tag=args.tag,
                    commit=args.commit,
                )
            elif args.command == "promote-10e-acceptance":
                result = service.promote_10e_acceptance(args.source)
            elif args.command == "roadmap-check-book":
                result = RoadmapReadinessService(
                    args.repo_root, args.evidence_root,
                ).check_book(
                    args.book_run, merged_review=args.merged_review, continuity_audits=args.continuity_audit,
                )
            elif args.command == "roadmap-assemble":
                result = RoadmapReadinessService(
                    args.repo_root, args.evidence_root,
                ).assemble_manifest(
                    source_commit=args.commit, book_run=args.book_run, drill_dir=args.drill_dir,
                    merged_review=args.merged_review, organizer_verification=args.organizer_verification,
                    release=args.release,
                )
            elif args.command == "roadmap-go-no-go":
                result = RoadmapReadinessService(
                    args.repo_root,
                    args.evidence_root,
                ).go_no_go()
            elif args.command == "roadmap-collect-release":
                result = _collect_roadmap_release(args)
            else:
                result = service.package(
                    args.output_dir,
                    expected_version=args.expected_version,
                    tag=args.tag,
                    commit=args.commit,
                )
    except ReleaseValidationError as exc:
        print(json.dumps({"result": "error", "error": str(exc)}))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
