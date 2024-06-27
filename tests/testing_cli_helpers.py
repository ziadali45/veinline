"""Shared CLI invocation helpers for laboratory testing tests."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from conftest import ACTOR, register_donor, run_cli
from testing_helpers import (
    COLLECTED,
    complete_panel_negative,
    confirm_positive,
    seed_donation_via_sql,
    seed_unit_via_sql,
)
from veinline.store import Store
from veinline.testing import TestCode


def make_cli_db(db: Path) -> Path:
    code, _ = register_donor(db)
    assert code == 0
    with Store(db) as store:
        seed_donation_via_sql(store, "DON-1")
        seed_unit_via_sql(store, "U-1", "DON-1")
    return db


def cli_json(db: Path, expected: int, *argv: str) -> dict[str, Any]:
    code, out = run_cli(db, "--json", *argv)
    assert code == expected, out
    payload: dict[str, Any] = json.loads(out)
    return payload


def lab_json(db: Path, expected: int, *argv: str) -> dict[str, Any]:
    return cli_json(db, expected, "--actor", ACTOR, "test", *argv)


def cli_text(db: Path, expected: int, *argv: str) -> str:
    code, out = run_cli(db, *argv)
    assert code == expected, out
    return out


def seed_cli(db: Path, action: str) -> None:
    with Store(db) as store:
        if action == "complete_panel":
            complete_panel_negative(store, "DON-1")
        elif action == "antibody":
            confirm_positive(store, "DON-1", TestCode.ANTIBODY_SCREEN, detail="anti-D")
        elif action == "lookback":
            seed_donation_via_sql(
                store, "P-1", status="released", collected=COLLECTED - timedelta(days=30)
            )
            seed_unit_via_sql(store, "U-PRIOR", "P-1", status="available")
            confirm_positive(store, "DON-1", TestCode.HIV_NAT)
        else:
            seed_donation_via_sql(
                store, "P-1", status="released", collected=COLLECTED - timedelta(days=10)
            )
