"""Repository behaviour: recording, panel, release, positive cascade."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import ACTOR, refused, seed_donation, seed_unit
from testing_helpers import (
    COLLECTED,
    GROUPING,
    HIV,
    TESTED,
    audit_actions,
    complete_panel_negative,
    donation_status,
    panel_of,
    record,
    release,
    seeded_store,
    unit_state,
)
from veinline.blood import BloodGroup
from veinline.store import Store
from veinline.test_algorithm import InterpretationStatus
from veinline.testing import Result, Stage
from veinline.testing_store import TestingStore


@pytest.fixture()
def seeded(store: Store) -> Store:
    return seeded_store(store)


def test_first_result_quarantines_collected_donation(seeded: Store) -> None:
    outcome = record(seeded, "DON-1", HIV, "initial", "negative")
    assert outcome.donation_status == "quarantined"
    assert donation_status(seeded, "DON-1") == "quarantined"
    assert outcome.interpretation.status is InterpretationStatus.CONFIRMED_NEGATIVE
    assert outcome.result_id.startswith("TR-")
    assert audit_actions(seeded, "donation", "DON-1") == [
        "test.result_recorded",
        "donation.quarantined",
    ]
    first_panel = panel_of(seeded)
    assert first_panel.donation.donor_id == "D-1"
    assert len(first_panel.results) == 1
    assert first_panel.results[0].performed_by == ACTOR
    missing = [i.test_code for i in first_panel.interpretations if i.valid_results == 0]
    assert HIV not in missing and len(missing) == 8
    assert first_panel.evaluation.blocking_codes == ("test_missing",) * 8


def test_record_validation_errors(seeded: Store) -> None:
    testing = TestingStore(seeded)
    refused(
        "donation_not_found",
        lambda: testing.record_result(
            "DON-X", HIV, Stage.INITIAL, Result.NEGATIVE, actor=ACTOR, performed_at=TESTED
        ),
    )
    refused(
        "blank_actor",
        lambda: testing.record_result(
            "DON-1", HIV, Stage.INITIAL, Result.NEGATIVE, actor=" ", performed_at=TESTED
        ),
    )
    refused(
        "result_before_collection",
        lambda: record(
            seeded, "DON-1", HIV, "initial", "negative", at=COLLECTED - timedelta(hours=1)
        ),
    )
    refused(
        "naive_datetime",
        lambda: record(
            seeded, "DON-1", HIV, "initial", "reactive", at=datetime(2026, 12, 20, 15, 0)
        ),
    )
    record(seeded, "DON-1", HIV, "initial", "reactive", at=TESTED + timedelta(hours=2))
    refused(
        "result_out_of_order", lambda: record(seeded, "DON-1", HIV, "repeat", "negative", at=TESTED)
    )
    refused(
        "invalid_result_sequence",
        lambda: record(
            seeded, "DON-1", HIV, "confirmatory", "negative", at=TESTED + timedelta(hours=3)
        ),
    )


def test_explicit_quarantine_and_conflicts(seeded: Store) -> None:
    testing = TestingStore(seeded)
    assert testing.quarantine_donation("DON-1", actor=ACTOR) == "quarantined"
    refused("already_quarantined", lambda: testing.quarantine_donation("DON-1", actor=ACTOR))
    seed_donation(seeded, "DON-2", status="released")
    refused("already_released", lambda: testing.quarantine_donation("DON-2", actor=ACTOR))
    seed_donation(seeded, "DON-3", status="discarded")
    refused("donation_discarded", lambda: testing.quarantine_donation("DON-3", actor=ACTOR))
    refused("donation_not_found", lambda: testing.panel_status("DON-X"))


def test_complete_panel_releases_units_with_expiry_hold(seeded: Store) -> None:
    seed_unit(seeded, "U-1", "DON-1")
    seed_unit(seeded, "U-2", "DON-1", expires_at=TESTED - timedelta(hours=1))
    seed_unit(seeded, "U-3", None, component_type="platelets")  # pooled-style unit
    seed_unit(seeded, "U-4", "DON-1", status="discarded")
    complete_panel_negative(seeded, "DON-1")
    complete_panel = panel_of(seeded)
    assert complete_panel.evaluation.releasable is True
    outcome = release(seeded)
    assert outcome.units_released == ("U-1",)
    assert outcome.units_held_expired == ("U-2",)
    assert donation_status(seeded, "DON-1") == "released"
    assert unit_state(seeded, "U-1") == ("available", "")
    assert unit_state(seeded, "U-2")[0] == "quarantined"
    assert unit_state(seeded, "U-3")[0] == "quarantined"  # pooled units never auto-released
    assert unit_state(seeded, "U-4")[0] == "discarded"
    actions = audit_actions(seeded, "donation", "DON-1")
    assert actions[-1] == "donation.released"
    assert audit_actions(seeded, "component_unit", "U-1") == ["component.available"]
    refused("already_released", lambda: release(seeded))
    refused("already_released", lambda: record(seeded, "DON-1", HIV, "initial", "negative"))


def test_blocked_release_lists_codes_and_changes_nothing(seeded: Store) -> None:
    seed_unit(seeded, "U-BLOCKED", "DON-1")
    record(seeded, "DON-1", HIV, "initial", "reactive")
    refused("release_blocked", lambda: release(seeded))
    blocked_panel = panel_of(seeded)
    codes = {(r.code, r.test_code) for r in blocked_panel.evaluation.blocking}
    assert ("test_pending_repeat", HIV) in codes
    assert ("test_missing", GROUPING) in codes
    assert donation_status(seeded, "DON-1") == "quarantined"
    assert unit_state(seeded, "U-BLOCKED")[0] == "quarantined"


def test_grouping_discrepancy_blocks_until_concordant_repeat(seeded: Store) -> None:
    complete_panel_negative(seeded, "DON-1", skip=(GROUPING,))
    record(seeded, "DON-1", GROUPING, "initial", "reactive", group=BloodGroup.A_POS)
    discrepancy_panel = panel_of(seeded)
    assert discrepancy_panel.evaluation.blocking_codes == ("grouping_discrepancy",)
    record(
        seeded,
        "DON-1",
        GROUPING,
        "repeat",
        "reactive",
        at=TESTED + timedelta(hours=1),
        group=BloodGroup.A_POS,
    )
    assert panel_of(seeded).evaluation.releasable is False
    resolved = record(
        seeded,
        "DON-1",
        GROUPING,
        "repeat",
        "negative",
        at=TESTED + timedelta(hours=2),
        group=BloodGroup.O_NEG,
    )
    assert resolved.interpretation.status is InterpretationStatus.CONFIRMED_NEGATIVE
    assert panel_of(seeded).evaluation.releasable is True
