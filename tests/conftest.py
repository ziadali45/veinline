"""Shared fixtures and factories for the test suite.

Seed data is built through domain creators and the real CLI entry
point, never raw inserts, so tests exercise the same paths operators
use. Helpers live here once instead of being copied per test module.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from veinline.blood import BloodGroup
from veinline.cli import main
from veinline.donors import Donor, Sex
from veinline.errors import VeinlineError
from veinline.store import Store

TODAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
ACTOR = "nurse-1"


@contextmanager
def raises_code(code: str) -> Iterator[None]:
    """Assert a VeinlineError with exactly this stable code is raised."""
    with pytest.raises(VeinlineError) as caught:
        yield
    assert caught.value.code == code


def make_donor(
    donor_id: str = "D-1",
    group: BloodGroup = BloodGroup.O_NEG,
    *,
    sex: Sex = Sex.FEMALE,
    weight_kg: float | None = 68.0,
    date_of_birth: date = date(1990, 4, 2),
    full_name: str = "Ada Example",
) -> Donor:
    return Donor(
        donor_id=donor_id,
        full_name=full_name,
        blood_group=group,
        date_of_birth=date_of_birth,
        sex=sex,
        weight_kg=weight_kg,
    )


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


def register_donor(db_path: Path, donor_id: str = "D-1", group: str = "O-") -> tuple[int, str]:
    return run_cli(
        db_path,
        "--actor",
        ACTOR,
        "donor",
        "add",
        "--id",
        donor_id,
        "--name",
        "Ada Example",
        "--blood-group",
        group,
        "--date-of-birth",
        "1990-04-02",
        "--sex",
        "female",
        "--weight-kg",
        "68",
    )
