"""Every documented veinline command runs as written.

Bash blocks in README.md and docs/*.md are the user-facing contract:
each ``uv run veinline ...`` line is executed in order against a
fresh database per file, so a renamed flag or subcommand fails here
instead of in a reader's terminal. A trailing ``# exit N`` comment
documents an expected negative answer (exit 1); anything else must
exit 0.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from veinline.cli import main

ROOT = Path(__file__).resolve().parent.parent
DOC_FILES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
DOC_FILES = [doc for doc in DOC_FILES if doc.name != "architecture.md"]
EXIT_COMMENT = re.compile(r"\s+# exit (\d+)$")


def documented_commands(path: Path) -> list[tuple[list[str], int]]:
    commands: list[tuple[list[str], int]] = []
    in_bash = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_bash = line.strip() == "```bash"
            continue
        if not in_bash or not line.startswith("uv run veinline"):
            continue
        expected = 0
        match = EXIT_COMMENT.search(line)
        text = line
        if match:
            expected = int(match.group(1))
            text = line[: match.start()]
        argv = shlex.split(text)[3:]  # drop "uv run veinline"
        commands.append((argv, expected))
    return commands


@pytest.mark.parametrize("doc", DOC_FILES, ids=lambda p: p.name)
def test_documented_commands_run(doc: Path, tmp_path: Path) -> None:
    commands = documented_commands(doc)
    assert commands, f"{doc.name} documents no veinline commands"
    database = str(tmp_path / "service.db")
    for documented, expected in commands:
        argv = [database if arg == "service.db" else arg for arg in documented]
        assert main(argv) == expected, f"{doc.name}: {' '.join(argv)}"
