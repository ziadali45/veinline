"""Shared CLI invocation helpers for laboratory testing tests."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from conftest import ACTOR, cli_json, register_donor, seed_donation, seed_unit
from testing_helpers import (
    COLLECTED,
    complete_panel_negative,
    confirm_positive,
)
from veinline.store import Store
from veinline.testing import TestCode


def make_cli_db(db: Path) -> Path:
    code, _ = register_donor(db)
    assert code == 0
    with Store(db) as store:
        seed_donation(store, "DON-1")
        seed_unit(store, "U-1", "DON-1")
    return db


def lab_json(db: Path, expected: int, *argv: str) -> dict[str, Any]:
    return cli_json(db, expected, "--actor", ACTOR, "test", *argv)


def record_argv(code: str, stage: str, result: str, *extra: str) -> tuple[str, ...]:
    return ("record", "DON-1", "--code", code, "--stage", stage, "--result", result, *extra)


def seed_cli(db: Path, action: str) -> None:
    with Store(db) as store:
        if action == "complete_panel":
            complete_panel_negative(store, "DON-1")
        elif action == "antibody":
            confirm_positive(store, "DON-1", TestCode.ANTIBODY_SCREEN, detail="anti-D")
        elif action == "lookback":
            seed_donation(store, "P-1", status="released",
                          collected_at=COLLECTED - timedelta(days=30))
            seed_unit(store, "U-PRIOR", "P-1", status="available")
            confirm_positive(store, "DON-1", TestCode.HIV_NAT)
        else:
            seed_donation(store, "P-1", status="released",
                          collected_at=COLLECTED - timedelta(days=10))
