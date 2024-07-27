"""CLI tests for the component command area, through the real entry point."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from component_helpers import (
    derive_whole_blood,
    seed_donation_via_sql,
    seed_platelet_parents,
    set_donation_status_via_sql,
)
from conftest import ACTOR, run_cli
from veinline.store import Store

AT = "2026-12-24T12:00"
CMD = "component"
DERIVE = (CMD, "derive", "DON-1", "--yield", "red_cells:280", "--yield", "plasma:250", "--at", AT)


def ok_text(db: Path, *argv: str) -> str:
    code, output = run_cli(db, "--actor", ACTOR, *argv)
    assert code == 0, output
    return output


def ok_json(db: Path, *argv: str) -> dict[str, object]:
    code, output = run_cli(db, "--json", "--actor", ACTOR, *argv)
    assert code == 0, output
    payload: dict[str, object] = json.loads(output)
    return payload


def err_json(db: Path, *argv: str) -> tuple[int, dict[str, object]]:
    code, output = run_cli(db, "--json", "--actor", ACTOR, *argv)
    return code, json.loads(output)


@pytest.fixture()
def derived_db(db: Path) -> Path:
    seed(db, derived=True)
    return db


def seed(db: Path, *, derived: bool = False, **kwargs: object) -> None:
    with Store(db) as store:
        if derived:
            derive_whole_blood(store, **kwargs)  # type: ignore[arg-type]
        else:
            seed_donation_via_sql(store, **kwargs)  # type: ignore[arg-type]


def unit_of(payload: dict[str, object]) -> dict[str, object]:
    unit = payload["unit"]
    assert isinstance(unit, dict)
    return unit


def units_of(payload: dict[str, object]) -> list[dict[str, object]]:
    units = payload["units"]
    assert isinstance(units, list)
    return units


def test_derive_text_and_json(db: Path) -> None:
    seed(db)
    output = ok_text(db, *DERIVE)
    assert "DON-1-RC1\tred_cells\tO-\tquarantined\t280ml" in output
    assert "DON-1-PLS1\tplasma" in output
    other = db.parent / "second.db"
    seed(other)
    payload = ok_json(other, *DERIVE)
    assert payload["count"] == 2
    assert units_of(payload)[0]["unit_id"] == "DON-1-RC1"
    assert units_of(payload)[0]["expires_at"] == "2027-02-04T08:00:00+00:00"
    assert units_of(payload)[0]["discard_reason"] is None


@pytest.mark.parametrize(
    ("argv", "code", "error"),
    [
        ((CMD, "derive", "DON-1", "--yield", "red_cells", "--at", AT), 2, "bad_yield"),
        ((CMD, "derive", "DON-1", "--yield", "red_cells:abc", "--at", AT), 2, "bad_yield"),
        ((CMD, "derive", "DON-1", "--yield", "serum:100", "--at", AT), 2, "unknown_component_type"),
        ((CMD, "derive", "GHOST", "--yield", "plasma:250", "--at", AT), 1, "donation_not_found"),
        (
            (CMD, "derive", "DON-2", "--yield", "plasma:250", "--at", AT),
            1,
            "missing_required_yield",
        ),
        ((CMD, "show", "GHOST"), 1, "unit_not_found"),
        ((CMD, "split", "DON-1-RC1", "--volumes", "abc", "--at", AT), 2, "bad_volumes"),
        (
            (CMD, "process", "DON-1-RC1", "--action", "zap", "--at", AT),
            2,
            "unknown_processing_action",
        ),
        ((CMD, "discard", "DON-1-RC1", "--reason", "dropped"), 2, "unknown_discard_reason"),
        ((CMD, "list", "--status", "issued"), 2, "unknown_component_status"),
        ((CMD, "list", "--group", "Z+"), 2, "unknown_blood_group"),
        (
            (CMD, "derive", "DON-1", "--yield", "plasma:250", "--at", "not-a-time"),
            2,
            "bad_datetime",
        ),
    ],
)
def test_cli_error_codes(derived_db: Path, argv: tuple[str, ...], code: int, error: str) -> None:
    seed(derived_db, donation_id="DON-2", donor_id="D-2")
    exit_code, payload = err_json(derived_db, *argv)
    assert (exit_code, payload["error"]) == (code, error)


def test_derive_without_actor_is_bad_input(db: Path) -> None:
    seed(db)
    code, output = run_cli(db, "--json", *DERIVE)
    assert (code, json.loads(output)["error"]) == (2, "blank_actor")


def test_process_discard_and_show_flow(derived_db: Path) -> None:
    frozen = ok_json(
        derived_db, CMD, "process", "DON-1-PLS1", "--action", "freeze", "--at", "2026-12-24T14:00"
    )
    assert unit_of(frozen)["frozen_at"] == "2026-12-24T14:00:00+00:00"
    output = ok_text(
        derived_db, CMD, "process", "DON-1-RC1", "--action", "irradiate", "--at", "2027-01-03T08:00"
    )
    assert "irradiate applied: DON-1-RC1" in output
    assert "expires 2027-01-31T08:00:00+00:00" in output
    discarded = ok_text(derived_db, CMD, "discard", "DON-1-RC1", "--reason", "haemolysed")
    assert discarded.startswith("discarded DON-1-RC1")
    shown = unit_of(ok_json(derived_db, CMD, "show", "DON-1-RC1"))
    assert (shown["status"], shown["discard_reason"]) == ("discarded", "haemolysed")


def test_release_blocked_then_allowed(derived_db: Path) -> None:
    code, payload = err_json(derived_db, CMD, "release", "DON-1-RC1", "--at", AT)
    assert (code, payload["error"]) == (1, "donation_not_released")
    with Store(derived_db) as store:
        set_donation_status_via_sql(store, "DON-1", "released")
    output = ok_text(derived_db, CMD, "release", "DON-1-RC1", "--at", AT)
    assert "released DON-1-RC1" in output
    assert "\tavailable\t" in output


def test_split_cryo_and_expire_commands(derived_db: Path) -> None:
    split = ok_json(derived_db, CMD, "split", "DON-1-RC1", "--volumes", "135,140", "--at", AT)
    assert [u["unit_id"] for u in units_of(split)] == ["DON-1-RC1-S1", "DON-1-RC1-S2"]
    ok_text(
        derived_db, CMD, "process", "DON-1-PLS1", "--action", "freeze", "--at", "2026-12-24T14:00"
    )
    cryo = ok_text(derived_db, CMD, "cryo", "DON-1-PLS1", "--at", "2027-01-23T08:00")
    assert "made DON-1-PLS1-CRY1\tcryoprecipitate" in cryo
    expired = ok_json(derived_db, CMD, "expire", "DON-1-RC1-S1", "--at", "2027-02-04T08:00")
    assert unit_of(expired)["status"] == "expired"


def test_pool_and_trace_commands(db: Path) -> None:
    with Store(db) as store:
        parent_ids = seed_platelet_parents(store)
    pool = unit_of(ok_json(db, CMD, "pool", *parent_ids, "--at", "2026-12-25T12:00"))
    assert (pool["volume_ml"], pool["donation_id"]) == (240, None)
    trace = ok_json(db, CMD, "trace", str(pool["unit_id"]))
    assert trace["source_donation_ids"] == ["DON-1", "DON-2", "DON-3", "DON-4"]
    ancestors = trace["ancestors"]
    assert isinstance(ancestors, list) and len(ancestors) == 4
    output = ok_text(db, CMD, "trace", parent_ids[0])
    assert f"descendants: {pool['unit_id']}" in output
    assert "source donations: DON-1" in output


def test_list_and_summary_commands(db: Path) -> None:
    seed(db, derived=True, platelet_ml=60)
    ok_text(db, CMD, "discard", "DON-1-PLT1", "--reason", "clotted")
    assert ok_json(db, CMD, "list", "--type", "plasma")["count"] == 1
    output = ok_text(
        db, CMD, "list", "--status", "quarantined", "--expiring-before", "2027-03-01T00:00"
    )
    assert "DON-1-RC1" in output and "DON-1-PLS1" not in output
    summary = ok_json(db, CMD, "summary")
    assert (summary["total_units"], summary["total_volume_ml"]) == (3, 530)
    assert summary["discards_by_reason"] == [{"reason": "clotted", "unit_count": 1}]
    text = ok_text(db, CMD, "summary")
    assert "discarded clotted\t1" in text and "total\t3\t530ml" in text


def test_list_empty_result(db: Path) -> None:
    code, output = run_cli(db, CMD, "list")
    assert (code, output.strip()) == (0, "no units found")
