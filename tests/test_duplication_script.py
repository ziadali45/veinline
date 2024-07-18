"""The duplication ratchet itself: measurement and ceiling exit code."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


def load_script() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "duplication.py"
    spec = importlib.util.spec_from_file_location("duplication", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_tree(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def test_measure_counts_duplicate_lines_and_blocks(tmp_path: Path) -> None:
    script = load_script()
    block = "\n".join(f"value_{index} = compute_{index}(argument)" for index in range(6))
    write_tree(
        tmp_path,
        {
            "src/a.py": block + "\nunique_a = 1\n",
            "src/b.py": block + "\nunique_b = 2\n",
            "tests/test_a.py": "assert True\n",
            "scripts/tool.py": "print('tool')\n",
        },
    )
    result = script.measure(tmp_path)
    assert result["files"] == 4
    assert result["repeated_blocks"] == 1
    assert result["filtered_duplicate_percent"] == 40.0


def test_trivial_lines_are_filtered_not_raw(tmp_path: Path) -> None:
    script = load_script()
    write_tree(
        tmp_path,
        {
            "src/a.py": "import os\n\n\ndef first():\n    return None\n",
            "src/b.py": "import os\n\n\ndef second():\n    return None\n",
            "tests/test_a.py": "assert True\n",
            "scripts/tool.py": "print('tool')\n",
        },
    )
    result = script.measure(tmp_path)
    assert result["duplicate_percent"] > result["filtered_duplicate_percent"]


def test_main_exits_nonzero_above_ceiling(capsys: pytest.CaptureFixture[str]) -> None:
    script = load_script()
    assert script.main(["--max-duplicate-percent", "0"]) == 1
    assert "exceeds ceiling" in capsys.readouterr().err
    assert script.main(["--max-duplicate-percent", "100"]) == 0
    assert "filtered_duplicate_percent=" in capsys.readouterr().out
