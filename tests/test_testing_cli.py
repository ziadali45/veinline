"""CLI flows: recording results, panel status, release."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR
from testing_cli_helpers import cli_json, cli_text, lab_json, make_cli_db, seed_cli


@pytest.fixture()
def cli_db(db: Path) -> Path:
    return make_cli_db(db)


def test_record_text_and_json(cli_db: Path) -> None:
    out = cli_text(
        cli_db,
        0,
        "--actor",
        ACTOR,
        "test",
        "record",
        "DON-1",
        "--code",
        "abo_rh_confirmation",
        "--stage",
        "initial",
        "--result",
        "negative",
        "--confirmed-group",
        "O-",
        "--performed-at",
        "2026-12-20T15:00",
    )
    assert "abo_rh_confirmation: confirmed_negative" in out
    assert "donation quarantined" in out
    recorded = lab_json(
        cli_db,
        0,
        "record",
        "DON-1",
        "--code",
        "hiv_nat",
        "--stage",
        "initial",
        "--result",
        "reactive",
        "--performed-at",
        "2026-12-20T16:00Z",
    )
    assert recorded["donation_status"] == "quarantined"
    assert recorded["interpretation"]["status"] == "pending_repeat"
    assert recorded["interpretation"]["next_stages"] == ["repeat"]
    assert recorded["result_id"].startswith("TR-")


@pytest.mark.parametrize(
    ("argv", "expected", "error"),
    [
        (
            ("record", "DON-1", "--code", "ebv", "--stage", "initial", "--result", "negative"),
            2,
            "unknown_test_code",
        ),
        (
            ("record", "DON-1", "--code", "hiv_nat", "--stage", "repeat", "--result", "negative"),
            2,
            "invalid_result_sequence",
        ),
    ],
)
def test_record_errors_exit_codes(
    cli_db: Path, argv: tuple[str, ...], expected: int, error: str
) -> None:
    assert lab_json(cli_db, expected, *argv)["error"] == error


def test_missing_actor_and_unknown_donation(cli_db: Path) -> None:
    no_actor = cli_json(
        cli_db,
        2,
        "test",
        "record",
        "DON-1",
        "--code",
        "hiv_nat",
        "--stage",
        "initial",
        "--result",
        "negative",
    )
    assert no_actor["error"] == "blank_actor"
    assert cli_json(cli_db, 1, "test", "panel", "DON-X")["error"] == "donation_not_found"


def test_panel_blocked_then_releasable_exit_codes(cli_db: Path) -> None:
    blocked = cli_json(cli_db, 1, "test", "panel", "DON-1")
    assert blocked["releasable"] is False
    assert blocked["donation_status"] == "collected"
    assert len(blocked["tests"]) == 9
    assert {r["code"] for r in blocked["blocking_reasons"]} == {"test_missing"}
    assert "blocked test_missing hiv_nat" in cli_text(cli_db, 1, "test", "panel", "DON-1")
    seed_cli(cli_db, "complete_panel")
    ready = cli_json(cli_db, 0, "test", "panel", "DON-1")
    assert ready["releasable"] is True
    assert ready["blocking_reasons"] == []
    grouping = next(t for t in ready["tests"] if t["test_code"] == "abo_rh_confirmation")
    assert grouping["confirmed_group"] == "O-"
    assert grouping["category"] == "grouping"


def test_release_blocked_payload_and_success(cli_db: Path) -> None:
    blocked = lab_json(cli_db, 1, "release", "DON-1", "--at", "2026-12-21T09:00")
    assert blocked["released"] is False
    assert len(blocked["blocking_reasons"]) == 9
    seed_cli(cli_db, "complete_panel")
    released = lab_json(cli_db, 0, "release", "DON-1", "--at", "2026-12-21T09:00")
    assert released == {
        "blocking_reasons": [],
        "donation_id": "DON-1",
        "released": True,
        "units_held_expired": [],
        "units_released": ["U-1"],
    }
    again = lab_json(cli_db, 1, "release", "DON-1")
    assert again["error"] == "already_released"
