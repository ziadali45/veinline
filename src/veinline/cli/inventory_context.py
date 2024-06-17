"""Shared plumbing for the inventory command modules."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TextIO

from veinline.cli.common import emit
from veinline.location_store import LocationStore
from veinline.placement_store import PlacementStore
from veinline.stock_store import StockStore
from veinline.target_store import TargetStore
from veinline.temperature_store import TemperatureStore
from veinline.timeutil import parse_datetime, utc_now

AT_HELP = "ISO datetime, for example 2026-12-24T09:30; naive values are read as UTC"
NOW_HELP = "ISO datetime to evaluate at; naive values are read as UTC (default: now)"


@dataclass(frozen=True)
class Stores:
    locations: LocationStore
    placements: PlacementStore
    stock: StockStore
    targets: TargetStore
    temperature: TemperatureStore


Handler = Callable[[argparse.Namespace, Stores, TextIO], int]


def at_moment(args: argparse.Namespace) -> datetime:
    return parse_datetime(args.at, "at") if args.at else utc_now()


def now_moment(args: argparse.Namespace) -> datetime:
    return parse_datetime(args.now, "now") if args.now else utc_now()


def optional_moment(text: str | None, field: str) -> datetime | None:
    return parse_datetime(text, field) if text else None


def emit_lines(
    args: argparse.Namespace, payload: dict[str, object], lines: list[str], out: TextIO
) -> None:
    """Emit a payload whose text form is one line per row."""
    emit(args, payload, "\n".join(lines), out)
