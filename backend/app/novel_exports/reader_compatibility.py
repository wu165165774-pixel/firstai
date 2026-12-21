from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .package_validation import (
    ExportPackageValidationError,
    validate_docx_package,
    validate_epub_package,
)


_MAX_DIAGNOSTIC_CHARACTERS = 4000
_DEFAULT_TIMEOUT_SECONDS = 120


class ReaderCompatibilityProbeError(RuntimeError):
    """The reader-compatibility probe could not validate its inputs."""


@dataclass(frozen=True)
class _CommandOutcome:
    return_code: int | None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


def _run_command(
    command: Sequence[str],
    *,
    timeout_seconds: int,
) -> _CommandOutcome:
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        return _CommandOutcome(
            return_code=None,
            stdout=exc.stdout or "",
            stderr=exc.stderr or "",
            error="command timed out",
        )
    except OSError:
        return _CommandOutcome(
            return_code=None,
            error="command could not be started",
        )
    return _CommandOutcome(
        return_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _resolve_executable(
    explicit: str | Path | None,
    candidates: Sequence[str],
) -> str | None:
    if explicit is not None:
        value = str(explicit)
        path = Path(value)
        if path.is_file():
            return str(path.resolve())
        return shutil.which(value)
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def _resolve_libreoffice(explicit: str | Path | None) -> str | None:
    resolved = _resolve_executable(explicit, ("soffice", "libreoffice"))
    if resolved or explicit is not None or os.name != "nt":
        return resolved
    for candidate in (
        Path("C:/Program Files/LibreOffice/program/soffice.com"),
        Path("C:/Program Files/LibreOffice/program/soffice.exe"),
    ):
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def _bounded_diagnostic(
    outcome: _CommandOutcome,
    replacements: Sequence[tuple[str, str]] = (),
) -> str | None:
    parts = [part.strip() for part in (outcome.stdout, outcome.stderr) if part]
    if outcome.error:
        parts.append(outcome.error)
    if not parts:
        return None
    value = "\n".join(parts)
    for original, replacement in replacements:
        if not original:
            continue
        value = value.replace(original, replacement)
        value = value.replace(original.replace("\\", "/"), replacement)
    if len(value) > _MAX_DIAGNOSTIC_CHARACTERS:
        value = value[:_MAX_DIAGNOSTIC_CHARACTERS] + "...[truncated]"
    return value


def _version_from(outcome: _CommandOutcome) -> str | None:
    text = "\n".join(
        part.strip() for part in (outcome.stdout, outcome.stderr) if part
    )
    for line in text.splitlines():
        normalized = " ".join(line.split())
        if normalized:
            return normalized[:256]
    return None


def _unavailable(tool: str) -> dict[str, object]:
    return {
        "status": "unavailable",
        "tool": tool,
        "version": None,
        "return_code": None,
        "diagnostic": "tool not found",
    }


def _probe_epubcheck(
    epub_path: Path,
    *,
    epubcheck: str | Path | None,
    epubcheck_jar: Path | None,
    java: str | Path | None,
    timeout_seconds: int,
) -> dict[str, object]:
    command_prefix: list[str]
    tool_label: str
    if epubcheck_jar is not None:
        jar_path = epubcheck_jar.resolve()
        java_path = _resolve_executable(java, ("java",))
        if not epubcheck_jar.is_file() or java_path is None:
            return _unavailable("epubcheck.jar")
        command_prefix = [java_path, "-jar", str(jar_path)]
        tool_label = "epubcheck.jar"
    else:
        executable = _resolve_executable(epubcheck, ("epubcheck",))
        if executable is None:
            return _unavailable("epubcheck")
        command_prefix = [executable]
        tool_label = Path(executable).name

    replacements = (
        (str(epub_path.resolve()), epub_path.name),
        (
            str(epubcheck_jar.resolve()) if epubcheck_jar is not None else "",
            "epubcheck.jar",
        ),
    )
    version_outcome = _run_command(
        [*command_prefix, "--help"],
        timeout_seconds=timeout_seconds,
    )
    version = _version_from(version_outcome)
    if version_outcome.return_code != 0 or version is None:
        return {
            "status": "failed",
            "tool": tool_label,
            "version": version,
            "return_code": version_outcome.return_code,
            "diagnostic": _bounded_diagnostic(
                version_outcome, replacements
            )
            or "version probe failed",
        }

    outcome = _run_command(
        [*command_prefix, str(epub_path.resolve()), "--failonwarnings"],
        timeout_seconds=timeout_seconds,
    )
    passed = outcome.return_code == 0
    return {
        "status": "pass" if passed else "failed",
        "tool": tool_label,
        "version": version,
        "return_code": outcome.return_code,
        "diagnostic": _bounded_diagnostic(outcome, replacements),
    }


def _probe_libreoffice(
    docx_path: Path,
    *,
    libreoffice: str | Path | None,
    timeout_seconds: int,
) -> dict[str, object]:
    executable = _resolve_libreoffice(libreoffice)
    if executable is None:
        return _unavailable("libreoffice")
    tool_label = Path(executable).name
    version_outcome = _run_command(
        [executable, "--version"],
        timeout_seconds=timeout_seconds,
    )
    version = _version_from(version_outcome)
    if version_outcome.return_code != 0 or version is None:
        return {
            "status": "failed",
            "tool": tool_label,
            "version": version,
            "return_code": version_outcome.return_code,
            "diagnostic": _bounded_diagnostic(version_outcome)
            or "version probe failed",
        }

    with tempfile.TemporaryDirectory(
        prefix="novelforge-reader-probe-"
    ) as temporary_root:
        temporary_path = Path(temporary_root)
        output_path = temporary_path / "output"
        profile_path = temporary_path / "profile"
        output_path.mkdir()
        profile_path.mkdir()
        outcome = _run_command(
            [
                executable,
                f"-env:UserInstallation={profile_path.resolve().as_uri()}",
                "--headless",
                "--nologo",
                "--nodefault",
                "--norestore",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                str(output_path.resolve()),
                str(docx_path.resolve()),
            ],
            timeout_seconds=timeout_seconds,
        )
        pdf_path = output_path / f"{docx_path.stem}.pdf"
        valid_pdf = False
        if outcome.return_code == 0 and pdf_path.is_file():
            try:
                pdf = pdf_path.read_bytes()
            except OSError:
                pdf = b""
            valid_pdf = pdf.startswith(b"%PDF-") and b"%%EOF" in pdf[-1024:]
        replacements = (
            (str(docx_path.resolve()), docx_path.name),
            (str(temporary_path.resolve()), "<temporary-directory>"),
        )
        diagnostic = _bounded_diagnostic(outcome, replacements)
        if outcome.return_code == 0 and not valid_pdf:
            diagnostic = (
                f"{diagnostic}\n" if diagnostic else ""
            ) + "conversion did not produce a valid PDF"
        passed = outcome.return_code == 0 and valid_pdf
        return {
            "status": "pass" if passed else "failed",
            "tool": tool_label,
            "version": version,
            "return_code": outcome.return_code,
            "diagnostic": diagnostic,
        }


def probe_reader_compatibility(
    *,
    docx_path: Path,
    epub_path: Path,
    epubcheck: str | Path | None = None,
    epubcheck_jar: Path | None = None,
    java: str | Path | None = None,
    libreoffice: str | Path | None = None,
    require_external: bool = False,
    timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, object]:
    """Validate reader packages internally and through available external tools."""

    if timeout_seconds < 1 or timeout_seconds > 900:
        raise ReaderCompatibilityProbeError(
            "timeout_seconds must be between 1 and 900"
        )
    if docx_path.suffix.casefold() != ".docx":
        raise ReaderCompatibilityProbeError("DOCX input must use the .docx suffix")
    if epub_path.suffix.casefold() != ".epub":
        raise ReaderCompatibilityProbeError("EPUB input must use the .epub suffix")
    try:
        docx = docx_path.read_bytes()
        epub = epub_path.read_bytes()
    except OSError as exc:
        raise ReaderCompatibilityProbeError(
            "reader package input is missing or unreadable"
        ) from exc
    try:
        validate_docx_package(docx)
        validate_epub_package(epub)
    except ExportPackageValidationError as exc:
        raise ReaderCompatibilityProbeError(
            f"internal package preflight failed: {exc}"
        ) from exc

    external = {
        "epubcheck": _probe_epubcheck(
            epub_path,
            epubcheck=epubcheck,
            epubcheck_jar=epubcheck_jar,
            java=java,
            timeout_seconds=timeout_seconds,
        ),
        "libreoffice": _probe_libreoffice(
            docx_path,
            libreoffice=libreoffice,
            timeout_seconds=timeout_seconds,
        ),
    }
    statuses = {item["status"] for item in external.values()}
    if "failed" in statuses:
        decision = "blocked"
        result = "error"
    elif statuses == {"pass"}:
        decision = "pass"
        result = "ok"
    elif require_external:
        decision = "blocked"
        result = "error"
    else:
        decision = "pending_external"
        result = "pending"
    return {
        "result": result,
        "decision": decision,
        "require_external": require_external,
        "packages": {
            "docx": {"file": docx_path.name, "internal": "pass"},
            "epub": {"file": epub_path.name, "internal": "pass"},
        },
        "external": external,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="novelforge-reader-compatibility",
        description=(
            "Run NovelForge structural preflight, EPUBCheck, and a "
            "LibreOffice DOCX-to-PDF rendering smoke test."
        ),
    )
    parser.add_argument("--docx", type=Path, required=True)
    parser.add_argument("--epub", type=Path, required=True)
    epubcheck_group = parser.add_mutually_exclusive_group()
    epubcheck_group.add_argument("--epubcheck")
    epubcheck_group.add_argument("--epubcheck-jar", type=Path)
    parser.add_argument("--java")
    parser.add_argument("--libreoffice")
    parser.add_argument(
        "--require-external",
        action="store_true",
        help="Treat any unavailable external validator as blocked.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=_DEFAULT_TIMEOUT_SECONDS,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = probe_reader_compatibility(
            docx_path=args.docx,
            epub_path=args.epub,
            epubcheck=args.epubcheck,
            epubcheck_jar=args.epubcheck_jar,
            java=args.java,
            libreoffice=args.libreoffice,
            require_external=args.require_external,
            timeout_seconds=args.timeout_seconds,
        )
    except ReaderCompatibilityProbeError as exc:
        print(
            json.dumps(
                {"result": "error", "decision": "blocked", "error": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if report["decision"] == "pass":
        return 0
    if report["decision"] == "pending_external":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
