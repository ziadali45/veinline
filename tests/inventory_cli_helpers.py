"""Shared CLI invocation helpers for inventory command tests."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, NOW, run_cli
from inventory_helpers import seed_stock_unit
from veinline.store import Store

NOW_ISO = NOW.isoformat()


def inv(db: Path, *argv: str, actor: str | None = ACTOR, json: bool = False) -> tuple[int, str]:
    flags: list[str] = []
    if actor is not None:
        flags += ["--actor", actor]
    if json:
        flags.append("--json")
    return run_cli(db, *flags, "inventory", *argv)


def expect(db: Path, code: int, *argv: str, **kwargs: object) -> str:
    actual, out = inv(db, *argv, **kwargs)  # type: ignore[arg-type]
    assert actual == code, f"expected exit {code}, got {actual}: {out}"
    return out


def add_fridge(db: Path, location_id: str = "FRIDGE-1", capacity: str = "10") -> None:
    expect(db, 0, "location-add", "--id", location_id, "--name", "Main fridge",
           "--kind", "refrigerator", "--capacity", capacity)


def fefo_argv(component: str, *extra: str) -> tuple[str, ...]:
    return ("fefo", "--component-type", component, *extra)


def seed(db: Path, unit_id: str, **kwargs: object) -> None:
    with Store(db) as store:
        seed_stock_unit(store, unit_id, **kwargs)  # type: ignore[arg-type]
