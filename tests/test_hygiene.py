import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_NAMES = {"STATE.md", "TODO.md", "PLAN.md", "NOTES.md", "SCRATCH.md", ".env"}
FORBIDDEN_SUFFIXES = (".db", ".log", ".pyc")


def tracked_files() -> list[str]:
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def test_no_internal_notes_or_secrets_tracked() -> None:
    offenders = [
        path
        for path in tracked_files()
        if Path(path).name in FORBIDDEN_NAMES
        or (Path(path).name.startswith(".env.") and Path(path).name != ".env.example")
        or path.endswith(FORBIDDEN_SUFFIXES)
        or "__pycache__" in path
    ]
    assert offenders == []


def test_gitignore_covers_required_patterns() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".env", "*.log", "__pycache__/", ".venv/", "STATE.md", "TODO.md"):
        assert pattern in gitignore
