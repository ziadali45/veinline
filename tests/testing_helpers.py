"""Shortcuts for laboratory testing tests.

Prerequisite donation/unit rows come from the shared ``seed_*``
helpers in conftest; every result goes through the real repository.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, seed_donation
from veinline.blood import BloodGroup
from veinline.donation_release import ReleaseOutcome, release_donation
from veinline.store import Store
from veinline.testing import REQUIRED_PANEL, Result, Stage, TestCode
from veinline.testing_store import PanelStatus, RecordOutcome, TestingStore

COLLECTED = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
TESTED = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
EXPIRES = datetime(2027, 1, 20, 9, 0, tzinfo=timezone.utc)
HIV = TestCode.HIV_NAT
GROUPING = TestCode.ABO_RH_CONFIRMATION
ANTIBODY = TestCode.ANTIBODY_SCREEN
MALARIA = TestCode.MALARIA_ANTIBODY
SYPHILIS = TestCode.SYPHILIS
HCV = TestCode.HCV_NAT


def record(
    store: Store,
    donation_id: str,
    code: TestCode,
    stage: Stage | str,
    result: Result | str,
    *,
    at: datetime = TESTED,
    group: BloodGroup | None = None,
    detail: str = "",
) -> RecordOutcome:
    parsed_stage = Stage.parse(stage) if isinstance(stage, str) else stage
    parsed_result = Result.parse(result) if isinstance(result, str) else result
    return TestingStore(store).record_result(
        donation_id,
        code,
        parsed_stage,
        parsed_result,
        actor=ACTOR,
        performed_at=at,
        confirmed_group=group,
        detail=detail,
    )


def panel_of(store: Store, donation_id: str = "DON-1") -> PanelStatus:
    return TestingStore(store).panel_status(donation_id)


def release(store: Store, donation_id: str = "DON-1", *, at: datetime = TESTED) -> ReleaseOutcome:
    return release_donation(store, donation_id, actor=ACTOR, released_at=at)


def complete_panel_negative(
    store: Store,
    donation_id: str,
    *,
    at: datetime = TESTED,
    group: BloodGroup = BloodGroup.O_NEG,
    skip: tuple[TestCode, ...] = (),
    malaria: bool = False,
) -> None:
    codes = [code for code in REQUIRED_PANEL if code not in skip]
    if malaria:
        codes.append(TestCode.MALARIA_ANTIBODY)
    for code in codes:
        confirmed = group if code is TestCode.ABO_RH_CONFIRMATION else None
        record(store, donation_id, code, "initial", "negative", at=at, group=confirmed)


def confirm_positive(
    store: Store, donation_id: str, code: TestCode, *, at: datetime = TESTED, detail: str = ""
) -> RecordOutcome:
    """Drive one screening test down the reactive confirmatory path."""
    steps = [(0, "initial", "reactive"), (1, "repeat", "reactive"), (2, "repeat", "negative")]
    for hours, stage, result in steps:
        record(store, donation_id, code, stage, result, at=at + timedelta(hours=hours))
    return record(
        store,
        donation_id,
        code,
        "confirmatory",
        "reactive",
        at=at + timedelta(hours=3),
        detail=detail,
    )


def donation_status(store: Store, donation_id: str) -> str:
    return str(store.scalar("SELECT status FROM donations WHERE donation_id = ?", (donation_id,)))


def unit_state(store: Store, unit_id: str) -> tuple[str, str]:
    row = store.query_one(
        "SELECT status, discard_reason FROM component_units WHERE unit_id = ?", (unit_id,)
    )
    assert row is not None
    return str(row["status"]), str(row["discard_reason"])


def audit_actions(store: Store, entity_type: str, entity_id: str) -> list[str]:
    return [entry["action"] for entry in store.audit_trail(entity_type, entity_id)]


def seeded_store(store: Store) -> Store:
    """One donor and one collected donation, ready for results."""
    seed_donation(store, "DON-1", collected_at=COLLECTED)
    return store
