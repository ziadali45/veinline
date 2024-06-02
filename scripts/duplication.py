"""Measure duplicated lines so copy-paste growth is visible in CI.

Reports exact duplicate non-blank, non-comment lines and repeated
six-line blocks across the source and test trees. The ceiling is a
ratchet: it may be lowered as duplication is removed, never raised to
make a red gate green.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TREES = ("src", "tests", "scripts")
BLOCK = 6
MIN_MEANINGFUL_LINE = 12


TRIVIAL = {"pass", "return", "return None", "else:", "try:", "finally:", ")", "]", "}"}


def _is_trivial(line: str) -> bool:
    return (
        line in TRIVIAL
        or line.startswith(("import ", "from ", "@", '"""', "'''"))
        or len(line) < MIN_MEANINGFUL_LINE
    )


def normalised_lines(path: Path, *, filtered: bool = False) -> list[str]:
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and not (filtered and _is_trivial(line)):
            lines.append(line)
    return lines


def measure(root: Path = ROOT) -> dict[str, float]:
    files = [path for tree in TREES for path in sorted((root / tree).rglob("*.py"))]

    def duplicate_share(filtered: bool) -> tuple[int, int]:
        lines = [line for path in files for line in normalised_lines(path, filtered=filtered)]
        counts = Counter(lines)
        duplicated = sum(count - 1 for count in counts.values() if count > 1)
        return duplicated, len(lines)

    duplicated, total = duplicate_share(filtered=False)
    filtered_duplicated, filtered_total = duplicate_share(filtered=True)
    blocks: Counter[tuple[str, ...]] = Counter()
    for path in files:
        lines = normalised_lines(path, filtered=True)
        for start in range(len(lines) - BLOCK + 1):
            blocks[tuple(lines[start : start + BLOCK])] += 1
    repeated_blocks = sum(count - 1 for count in blocks.values() if count > 1)
    return {
        "files": float(len(files)),
        "lines": float(total),
        "duplicate_lines": float(duplicated),
        "duplicate_percent": (100.0 * duplicated / total) if total else 0.0,
        "filtered_duplicate_percent": (
            100.0 * filtered_duplicated / filtered_total if filtered_total else 0.0
        ),
        "repeated_blocks": float(repeated_blocks),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-duplicate-percent", type=float, default=8.0)
    args = parser.parse_args(argv)
    result = measure()
    print(
        f"files={result['files']:.0f} lines={result['lines']:.0f} "
        f"duplicate_lines={result['duplicate_lines']:.0f} "
        f"duplicate_percent={result['duplicate_percent']:.2f} "
        f"filtered_duplicate_percent={result['filtered_duplicate_percent']:.2f} "
        f"repeated_{BLOCK}_line_blocks={result['repeated_blocks']:.0f}"
    )
    if result["filtered_duplicate_percent"] > args.max_duplicate_percent:
        print(
            f"filtered duplication {result['filtered_duplicate_percent']:.2f}% exceeds ceiling "
            f"{args.max_duplicate_percent:.2f}%",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
