"""Guard: internal working notes and private files never enter the tree."""

from __future__ import annotations

import subprocess
from pathlib import Path

FORBIDDEN_NAMES = {
    "STATE.md",
    "TODO.md",
    "PLAN.md",
    "NOTES.md",
    "SCRATCH.md",
    ".env",
}
FORBIDDEN_SUFFIXES = (".db", ".log", ".pyc")


def tracked_files() -> list[str]:
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists():
        return []
    out = subprocess.run(
        ["git", "ls-files"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


def test_no_internal_notes_tracked() -> None:
    offenders = [
        path
        for path in tracked_files()
        if Path(path).name in FORBIDDEN_NAMES or path.endswith(FORBIDDEN_SUFFIXES)
    ]
    assert offenders == []


def test_version_is_semver() -> None:
    from kilnkeeper import __version__

    parts = __version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)
