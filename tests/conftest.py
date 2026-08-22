"""Shared fixtures and factories for the test suite.

Seed data is built through domain creators and the real CLI entry
point wherever the creator is the subject under test. The two
``seed_*`` helpers are the documented exception: later-stage tests
(components, testing, inventory) insert prerequisite donation/unit
rows directly through one shared implementation instead of copying
SQL per area. Helpers live here once, not copied per module.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TypeVar

import pytest

from veinline.blood import BloodGroup
from veinline.cli import main
from veinline.donors import Donor, Sex
from veinline.errors import VeinlineError
from veinline.store import Store
from veinline.timeutil import format_datetime

TODAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
ACTOR = "nurse-1"

RecordT = TypeVar("RecordT")


def build(record_type: type[RecordT], defaults: dict[str, object],
          changes: dict[str, object]) -> RecordT:
    """One record from factory defaults with per-test overrides.

    Area factories spell their defaults once and pass the caller's
    ``**changes`` through here instead of repeating the merge.
    """
    return record_type(**{**defaults, **changes})  # type: ignore[arg-type]


def refused(code: str, call: Callable[[], object]) -> None:
    """Assert ``call`` is refused with exactly this error code."""
    with raises_code(code):
        call()


@contextmanager
def raises_code(code: str) -> Iterator[None]:
    """Assert a VeinlineError with exactly this stable code is raised."""
    with pytest.raises(VeinlineError) as caught:
        yield
    assert caught.value.code == code


def make_donor(donor_id: str = "D-1", group: BloodGroup = BloodGroup.O_NEG, *,
               sex: Sex = Sex.FEMALE, weight_kg: float | None = 68.0,
               date_of_birth: date = date(1990, 4, 2), full_name: str = "Ada Example") -> Donor:
    return Donor(donor_id=donor_id, full_name=full_name, blood_group=group,
                 date_of_birth=date_of_birth, sex=sex, weight_kg=weight_kg)


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "service.db") as opened:
        yield opened


@pytest.fixture()
def store_with_donor(store: Store) -> Store:
    store.add_donor(make_donor(), actor=ACTOR, today=TODAY)
    return store


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "service.db"


def run_cli(db_path: Path, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--db", str(db_path), *argv], out=out)
    return code, out.getvalue()


def cli_json(db_path: Path, expect: int, *argv: str) -> dict[str, object]:
    """Run the CLI with --json, assert the exit code, return the payload."""
    code, text = run_cli(db_path, "--json", *argv)
    assert code == expect, text
    payload: dict[str, object] = json.loads(text)
    return payload


def assert_blank_actor(db_path: Path, *argv: str) -> None:
    """A mutating command without ``--actor`` is refused, exit 2."""
    assert cli_json(db_path, 2, *argv)["error"] == "blank_actor"


def fraction_at(payload: dict[str, object], *keys: str) -> object:
    """The exact fraction spelling at a nested JSON payload path."""
    node: object = payload
    for key in keys:
        assert isinstance(node, dict)
        node = node[key]
    assert isinstance(node, dict)
    return node["fraction"]


def audit_values(store: Store, column: str) -> list[object]:
    """One audit_log column in audit order, for actor/action checks."""
    return [row[column] for row in store.query(
        f"SELECT {column} FROM audit_log ORDER BY audit_id")]


def cli_text(db_path: Path, expect: int, *argv: str) -> str:
    """Run the CLI, assert the exit code, return stdout."""
    code, text = run_cli(db_path, *argv)
    assert code == expect, text
    return text


def register_donor(db_path: Path, donor_id: str = "D-1", group: str = "O-") -> tuple[int, str]:
    return run_cli(db_path, "--actor", ACTOR, "donor", "add", "--id", donor_id,
                   "--name", "Ada Example", "--blood-group", group,
                   "--date-of-birth", "1990-04-02", "--sex", "female", "--weight-kg", "68")


def seed_donation(store: Store, donation_id: str = "DON-1", *, donor_id: str = "D-1",
                  status: str = "collected", donation_type: str = "whole_blood",
                  blood_group: str | BloodGroup = "O-", collected_at: datetime | None = None,
                  volume_ml: int = 450) -> str:
    """Insert one donation row directly.

    For tests whose subject is a later stage (testing, inventory)
    and which need a prerequisite donation without exercising the
    collection flow. Collection behaviour itself is tested through
    the real creators.
    """
    collected = collected_at or (NOW - timedelta(days=4))
    group = blood_group.value if isinstance(blood_group, BloodGroup) else blood_group
    if not store.exists("SELECT 1 FROM donors WHERE donor_id = ?", (donor_id,)):
        store.add_donor(make_donor(donor_id, BloodGroup.parse(group)), actor=ACTOR, today=TODAY)
    store.execute(
        "INSERT INTO donations (donation_id, donor_id, donation_type, status,"
        " blood_group, collected_at, volume_ml) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (donation_id, donor_id, donation_type, status, group, format_datetime(collected),
         volume_ml))
    return donation_id


def seed_unit(store: Store, unit_id: str, donation_id: str | None, *,
              component_type: str = "red_cells", blood_group: str = "O-",
              status: str = "quarantined", volume_ml: int = 280,
              collected_at: datetime | None = None, expires_at: datetime | None = None,
              location_id: str | None = None) -> None:
    """Insert one component-unit row directly; see seed_donation."""
    collected = collected_at or (NOW - timedelta(days=4))
    expires = expires_at or (NOW + timedelta(days=20))
    store.execute(
        "INSERT INTO component_units (unit_id, donation_id, component_type,"
        " blood_group, status, volume_ml, collected_at, expires_at, created_at,"
        " location_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (unit_id, donation_id, component_type, blood_group, status, volume_ml,
         format_datetime(collected), format_datetime(expires), format_datetime(collected),
         location_id))


@pytest.fixture()
def db_with_donor(db: Path) -> Path:
    code, _ = register_donor(db)
    assert code == 0
    return db
