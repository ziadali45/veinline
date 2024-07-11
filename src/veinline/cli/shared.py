"""Helpers shared by the collection command areas.

Paging flags and list emission look the same in every area; defining
them once keeps the flag names and payload shape consistent. (These
belong in cli/common.py once the coordinator lands the areas.)
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import emit

DATETIME_HELP = "ISO datetime, YYYY-MM-DDTHH:MM; naive values are read as UTC"


def add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0)


def emit_listing(
    args: argparse.Namespace,
    key: str,
    entries: list[dict[str, object]],
    lines: list[str],
    empty_text: str,
    *,
    out: TextIO,
) -> None:
    emit(args, {key: entries, "count": len(entries)}, "\n".join(lines) or empty_text, out)
