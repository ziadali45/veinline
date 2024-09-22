"""Shared plumbing for the inventory command modules."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TextIO

from veinline.location_store import LocationStore
from veinline.placement_store import PlacementStore
from veinline.stock_store import StockStore
from veinline.target_store import TargetStore
from veinline.temperature_store import TemperatureStore
from veinline.timeutil import parse_datetime

NOW_HELP = "ISO datetime to evaluate at; naive values are read as UTC (default: now)"


@dataclass(frozen=True)
class Stores:
    locations: LocationStore
    placements: PlacementStore
    stock: StockStore
    targets: TargetStore
    temperature: TemperatureStore


Handler = Callable[[argparse.Namespace, Stores, TextIO], int]


def optional_moment(text: str | None, field: str) -> datetime | None:
    return parse_datetime(text, field) if text else None
