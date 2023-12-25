"""The README must not lie: its quick-start commands actually run."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from kilnkeeper.cli import build_parser, main

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
COMMAND_REFERENCE = ROOT / "docs" / "command-reference.md"


def quick_start_commands() -> list[list[str]]:
    text = README.read_text(encoding="utf-8")
    section = text.split("## Quick start", 1)[1].split("##", 1)[0]
    commands = []
    for line in section.splitlines():
        line = line.strip()
        if line.startswith("kilnkeeper "):
            commands.append(shlex.split(line)[1:])
    return commands


def test_readme_quick_start_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commands = quick_start_commands()
    assert len(commands) >= 4, "quick start should show init, member, resource, list"
    db = str(tmp_path / "studio.db")
    for argv in commands:
        argv = [db if arg == "studio.db" else arg for arg in argv]
        assert main(argv) == 0, f"README command failed: kilnkeeper {' '.join(argv)}"
    assert "Ada Lovelace" in capsys.readouterr().out


def test_readme_documents_every_top_level_command() -> None:
    text = README.read_text(encoding="utf-8")
    documented = set(re.findall(r"^- `(\w+)", text, flags=re.MULTILINE))
    commands = (
        "init",
        "member",
        "resource",
        "booking",
        "piece",
        "program",
        "load",
        "billing",
        "plan",
        "membership",
        "material",
        "glaze",
    )
    for command in commands:
        assert command in documented, f"README does not document `{command}`"


def test_command_reference_covers_every_leaf_command() -> None:
    text = COMMAND_REFERENCE.read_text(encoding="utf-8")
    _parser, handlers = build_parser()
    missing = [
        f"{command} {subcommand}".strip()
        for command, subcommand in handlers
        if f"`{command} {subcommand}".strip() not in text and f"`{command}`" not in text
    ]
    assert missing == []
