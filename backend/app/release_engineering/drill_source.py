"""Identify the backend actually exercised by an isolated recovery drill."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath

from app.release_engineering.service import _BACKEND_TOOLS, ReleaseEngineeringService


def backend_fingerprints(backend: Path) -> dict[str, str]:
    """Keep the full checkout binding and separately identify the shipped backend."""
    files = [p for folder in ("app", "scripts") for p in (backend / folder).rglob("*.py")]
    files.extend(backend / name for name in (
        "pyproject.toml", "requirements.txt", "requirements.lock", "uv.lock", "Dockerfile", ".dockerignore",
    ) if (backend / name).is_file())
    if not files or any(p.resolve() != p for p in files):
        raise ValueError("Backend source must exist without symbolic links.")
    hashes = {p.relative_to(backend).as_posix(): hashlib.sha256(
        p.read_bytes().replace(b"\r\n", b"\n")
    ).hexdigest() for p in files}
    shipped = {
        name: sha for name, sha in hashes.items()
        if ReleaseEngineeringService._wanted(PurePosixPath("backend") / name)
        and (not name.startswith("scripts/") or name.removeprefix("scripts/") in _BACKEND_TOOLS)
    }

    def digest(values):
        return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    return {"backend_source_sha256": digest(hashes), "release_backend_sha256": digest(shipped)}


def backend_source_sha256(backend: Path) -> str:
    return backend_fingerprints(backend)["backend_source_sha256"]


def drill_source(backend: Path) -> dict:
    """A detached backend mount or dirty checkout can produce rehearsal evidence only."""
    backend = backend.resolve()
    fingerprints = backend_fingerprints(backend)
    repo = backend.parent

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True, check=True, timeout=30).stdout.strip()

    commit = None
    try:
        if (backend.name == "backend" and Path(git("rev-parse", "--show-toplevel")).resolve() == repo
                and not git("status", "--porcelain", "--untracked-files=all")
                and git("ls-files", "backend/app")
                and not git("ls-files", "--others", "--ignored", "--exclude-standard",
                            "backend/app/*.py", "backend/scripts/*.py")):
            tip = git("rev-parse", "HEAD")
            if re.fullmatch("[0-9a-f]{40}", tip):
                commit = tip
    except (OSError, subprocess.SubprocessError):
        pass
    return {"source_commit": commit, **fingerprints, "rehearsal_only": commit is None}
