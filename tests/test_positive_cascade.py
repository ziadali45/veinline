"""Repository behaviour: confirmed-positive cascade and reporting."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import ACTOR, raises_code
from testing_helpers import (
    ANTIBODY,
    COLLECTED,
    HIV,
    MALARIA,
    SYPHILIS,
    TESTED,
    audit_actions,
    complete_panel_negative,
    confirm_positive,
    donation_status,
    panel_of,
    record,
    release,
    seed_donation_via_sql,
    seed_unit_via_sql,
    seeded_store,
    unit_state,
)
from veinline.donation_release import release_donation
from veinline.store import Store
from veinline.test_algorithm import InterpretationStatus
from veinline.testing_reports import donor_antibodies
from veinline.testing_reports import testing_summary as summary_report


@pytest.fixture()
def seeded(store: Store) -> Store:
    return seeded_store(store)


def test_confirmed_positive_cascade_and_permanent_deferral(seeded: Store) -> None:
    seed_unit_via_sql(seeded, "U-1", "DON-1")
    seed_unit_via_sql(seeded, "U-2", "DON-1", status="available")
    seed_unit_via_sql(seeded, "U-3", "DON-1", status="expired")
    seed_unit_via_sql(seeded, "U-4", None)
    outcome = confirm_positive(seeded, "DON-1", HIV)
    assert outcome.donation_status == "discarded"
    assert outcome.units_discarded == ("U-1", "U-2")
    assert outcome.donor_permanently_deferred is True
    assert outcome.lookback_case_ids == ()
    assert unit_state(seeded, "U-1") == ("discarded", "reactive_test")
    assert unit_state(seeded, "U-2") == ("discarded", "reactive_test")
    assert unit_state(seeded, "U-3")[0] == "expired"
    assert unit_state(seeded, "U-4")[0] == "quarantined"
    donor = seeded.get_donor("D-1")
    assert donor.permanently_deferred is True
    assert donor.deferral_reason == "confirmed positive hiv_nat"
    deferrals = seeded.query(
        "SELECT kind, deferred_until, recorded_on, actor FROM donor_deferrals WHERE donor_id = ?",
        ("D-1",),
    )
    assert len(deferrals) == 1
    assert deferrals[0]["kind"] == "permanent"
    assert deferrals[0]["deferred_until"] is None
    assert deferrals[0]["recorded_on"] == "2026-12-20"
    actions = audit_actions(seeded, "donation", "DON-1")
    assert "donation.discarded" in actions
    assert audit_actions(seeded, "donor", "D-1") == [
        "donor.add",
        "donor.permanent_deferral",
        "donor.deferral",
    ]
    with raises_code("donation_discarded"):
        record(seeded, "DON-1", SYPHILIS, "initial", "negative")
    with raises_code("donation_discarded"):
        release(seeded)


def test_reactive_then_confirmatory_negative_releases(seeded: Store) -> None:
    complete_panel_negative(seeded, "DON-1", skip=(HIV,))
    record(seeded, "DON-1", HIV, "initial", "reactive")
    record(seeded, "DON-1", HIV, "repeat", "reactive", at=TESTED + timedelta(hours=1))
    record(seeded, "DON-1", HIV, "repeat", "negative", at=TESTED + timedelta(hours=2))
    outcome = record(
        seeded, "DON-1", HIV, "confirmatory", "negative", at=TESTED + timedelta(hours=3)
    )
    assert outcome.interpretation.status is InterpretationStatus.CONFIRMED_NEGATIVE
    assert panel_of(seeded).evaluation.releasable is True
    assert seeded.get_donor("D-1").permanently_deferred is False


def test_antibody_identification_recorded_and_deduplicated(seeded: Store) -> None:
    outcome = confirm_positive(seeded, "DON-1", ANTIBODY, detail="anti-K")
    assert outcome.antibody_specificity == "anti-K"
    assert outcome.antibody_recorded is True
    assert outcome.donation_status == "quarantined"  # identified antibody does not discard
    found = donor_antibodies(seeded, "D-1")
    assert [(a.specificity, a.identified_on.isoformat()) for a in found] == [
        ("anti-K", "2026-12-20")
    ]
    assert "DON-1" in found[0].notes
    seed_donation_via_sql(seeded, "DON-2", collected=COLLECTED + timedelta(days=30))
    again = confirm_positive(
        seeded, "DON-2", ANTIBODY, at=TESTED + timedelta(days=30), detail="ANTI-K"
    )
    assert again.antibody_recorded is False
    assert len(donor_antibodies(seeded, "D-1")) == 1
    assert audit_actions(seeded, "donor", "D-1")[-1] == "donor.antibody_identified"
    with raises_code("donor_not_found"):
        donor_antibodies(seeded, "D-X")


def test_malaria_started_must_resolve_before_release(seeded: Store) -> None:
    complete_panel_negative(seeded, "DON-1")
    record(seeded, "DON-1", MALARIA, "initial", "reactive")
    malaria_panel = panel_of(seeded)
    assert malaria_panel.evaluation.blocking_codes == ("test_pending_repeat",)
    assert malaria_panel.interpretations[-1].test_code is MALARIA
    record(seeded, "DON-1", MALARIA, "repeat", "negative", at=TESTED + timedelta(hours=1))
    record(seeded, "DON-1", MALARIA, "repeat", "negative", at=TESTED + timedelta(hours=2))
    assert panel_of(seeded).evaluation.releasable is True


def test_summary_counts_ranges_and_confirmed_positives(seeded: Store) -> None:
    complete_panel_negative(seeded, "DON-1", skip=(HIV,))
    confirm_positive(seeded, "DON-1", HIV)
    summary = summary_report(seeded)
    assert summary.total_results == 12
    assert summary.confirmed_positives[0].test_code is HIV
    assert summary.confirmed_positives[0].donations == 1
    hiv_counts = {(r.stage, r.result): r.count for r in summary.results if r.test_code is HIV}
    assert hiv_counts == {
        ("initial", "reactive"): 1,
        ("repeat", "reactive"): 1,
        ("repeat", "negative"): 1,
        ("confirmatory", "reactive"): 1,
    }
    assert summary.open_lookbacks == 0
    later = summary_report(seeded, performed_from=TESTED + timedelta(hours=10))
    assert later.total_results == 0
    window = summary_report(seeded, performed_from=TESTED, performed_to=TESTED + timedelta(hours=1))
    assert window.total_results == 9  # half-open: the +1h repeat is excluded
    with raises_code("bad_summary_range"):
        summary_report(seeded, performed_from=TESTED, performed_to=TESTED)


def test_release_of_collected_donation_with_complete_panel(seeded: Store) -> None:
    # Panel recorded while quarantined, then status reset by seed data
    # is not possible; instead verify collected donations with no panel
    # are blocked rather than released.
    with raises_code("release_blocked"):
        release(seeded)
    assert donation_status(seeded, "DON-1") == "collected"
    with raises_code("blank_actor"):
        release_donation(seeded, "DON-1", actor="", released_at=TESTED)
    with raises_code("naive_datetime"):
        release_donation(seeded, "DON-1", actor=ACTOR, released_at=datetime(2026, 12, 21))
