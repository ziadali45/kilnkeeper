"""Guard: internal working notes and private files never enter the tree."""

from __future__ import annotations

import re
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


SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{30,}\b"),
)


def test_no_secret_patterns_tracked() -> None:
    """CI fails if a commit ever adds an obvious credential pattern."""
    root = Path(__file__).resolve().parent.parent
    offenders: list[str] = []
    for path in tracked_files():
        if path == "tests/test_hygiene.py":
            continue
        try:
            text = (root / path).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if any(pattern.search(text) for pattern in SECRET_PATTERNS):
            offenders.append(path)
    assert offenders == []


def test_version_is_semver() -> None:
    from kilnkeeper import __version__

    parts = __version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)
