"""Export and validate R8 full-Edition blind-review artifacts offline."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.book_edition.storage import BookEditionNotFoundError
from app.novel_exports.edition_blind_review import (
    EditionBlindReviewError,
    _loads_json_without_duplicate_keys,
    merge_edition_human_rating,
    publish_edition_blind_review_artifacts,
    read_frozen_edition_read_only,
)


def _under_root(root: Path, raw: str | Path, *, must_exist: bool = False) -> Path:
    value = Path(raw)
    if not value.is_absolute():
        value = root / value
    resolved = value.resolve(strict=must_exist)
    if resolved == root:
        raise ValueError("an artifact path cannot be the isolated root itself")
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("all Edition review paths must stay under --data-root") from exc
    return resolved


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _write_create_only(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{path.name}.", suffix=".tmp",
            dir=path.parent, delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary_path, path)
        except FileExistsError as exc:
            raise FileExistsError(f"refusing to overwrite existing artifact: {path}") from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def export_command(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.data_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("--data-root must be an existing isolated directory")
    database = _under_root(root, args.database, must_exist=True)
    output_dir = _under_root(root, args.output_dir)
    if not database.is_file():
        raise ValueError("--database must identify a file")

    edition = read_frozen_edition_read_only(
        database,
        novel_id=args.novel_id,
        edition_id=args.edition_id,
    )
    mapping, packet_path, mapping_path = publish_edition_blind_review_artifacts(
        edition,
        output_dir,
        sample_id=args.sample_id,
    )

    return {
        "result": "ok",
        "database_written": False,
        "reader_packet": str(packet_path),
        "organizer_mapping": str(mapping_path),
        "blind_sample_id": mapping["blind_sample_id"],
        "chapter_count": mapping["edition"]["chapter_count"],
        "reader_packet_sha256": mapping["reader_packet_sha256"],
        "release_decision": "pending",
    }


def merge_command(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.data_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("--data-root must be an existing isolated directory")
    packet_path = _under_root(root, args.packet, must_exist=True)
    mapping_path = _under_root(root, args.mapping, must_exist=True)
    rating_path = _under_root(root, args.rating, must_exist=True)
    output_path = _under_root(root, args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        mapping = _loads_json_without_duplicate_keys(
            mapping_path.read_text(encoding="utf-8")
        )
        rating = _loads_json_without_duplicate_keys(
            rating_path.read_text(encoding="utf-8")
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("mapping and rating inputs must be valid UTF-8 JSON") from exc
    if not isinstance(mapping, dict) or not isinstance(rating, dict):
        raise ValueError("mapping and rating inputs must be JSON objects")

    merged = merge_edition_human_rating(
        packet_bytes=packet_path.read_bytes(),
        mapping=mapping,
        rating_payload=rating,
    )
    _write_create_only(output_path, _json_bytes(merged))
    return {
        "result": "ok",
        "input_files_written": False,
        "output": str(output_path),
        "blind_sample_id": merged["blind_sample_id"],
        "human_quality_status": merged["human_quality_status"],
        "release_decision": merged["release_decision"],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    export = commands.add_parser(
        "export", help="create a reader ZIP and separate organizer mapping",
    )
    export.add_argument("--data-root", required=True, type=Path)
    export.add_argument("--database", required=True)
    export.add_argument("--novel-id", required=True)
    export.add_argument("--edition-id", required=True)
    export.add_argument("--output-dir", required=True)
    export.add_argument("--sample-id")
    export.set_defaults(handler=export_command)

    merge = commands.add_parser(
        "merge", help="validate a human rating and bind it to the frozen Edition",
    )
    merge.add_argument("--data-root", required=True, type=Path)
    merge.add_argument("--packet", required=True)
    merge.add_argument("--mapping", required=True)
    merge.add_argument("--rating", required=True)
    merge.add_argument("--output", required=True)
    merge.set_defaults(handler=merge_command)
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    try:
        result = args.handler(args)
    except (EditionBlindReviewError, BookEditionNotFoundError, OSError, ValueError) as exc:
        parser.exit(2, f"r8-edition-human-review: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
