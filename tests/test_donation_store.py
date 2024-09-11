"""Donation repository: collection rules, lifecycle, reporting."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from donation_helpers import COLLECTED_AT, collect, collect_on, make_session, open_session
from veinline.blood import BloodGroup
from veinline.donation_reports import collection_totals, donor_history
from veinline.donation_store import (
    collect_donation,
    get_donation,
    history_facts,
    list_donations,
    transition_donation,
)
from veinline.donations import DonationStatus, DonationType, VolumeClass
from veinline.errors import VeinlineError
from veinline.labels import format_label, label_check
from veinline.session_store import SessionStore
from veinline.store import Store

WHOLE = DonationType.WHOLE_BLOOD
PLATELET = DonationType.PLATELET_APHERESIS


def test_collect_records_snapshot_label_and_audit(store_with_donor: Store) -> None:
    donation = collect(store_with_donor, notes="  first donation  ")
    assert donation.status is DonationStatus.COLLECTED
    assert donation.blood_group is BloodGroup.O_NEG
    assert donation.eligibility_reason_codes == ()
    assert donation.label_check == label_check("DON-1")
    assert donation.label == format_label("DON-1")
    assert donation.notes == "first donation"
    assert donation.volume_class is VolumeClass.ACCEPTABLE
    trail = store_with_donor.audit_trail("donation", "DON-1")
    assert [row["action"] for row in trail] == ["donation.collect"]
    assert "whole_blood 450ml" in trail[0]["detail"]


def test_collect_under_volume_whole_blood_is_flagged(store_with_donor: Store) -> None:
    donation = collect(store_with_donor, volume_ml=320)
    assert donation.volume_class is VolumeClass.UNDER_VOLUME
    assert not donation.suitable_for_components


def test_collect_refuses_unknown_donor_and_duplicate(store_with_donor: Store) -> None:
    refused("donor_not_found", lambda: collect(store_with_donor, donor_id="D-404"))
    collect_on(store_with_donor, "DON-1", date(2026, 9, 1))
    refused("duplicate_donation", lambda: collect(store_with_donor))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"volume_ml": 60}, "volume_ml_out_of_range"),
        ({"volume_ml": 700}, "volume_ml_out_of_range"),
        ({"haemoglobin_g_l": 20}, "haemoglobin_g_l_out_of_range"),
        ({"haemoglobin_g_l": 110}, "donor_ineligible"),
    ],
)
def test_collect_refuses_bad_captures(
    store_with_donor: Store, overrides: dict[str, object], code: str
) -> None:
    refused(code, lambda: collect(store_with_donor, **overrides))
    assert list_donations(store_with_donor) == ()


def test_second_whole_blood_inside_interval_is_refused(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-1", date(2026, 9, 20))
    with pytest.raises(VeinlineError) as caught:
        collect_on(store_with_donor, "DON-2", date(2026, 10, 20))
    assert caught.value.code == "donor_ineligible"
    assert "whole_blood_interval_not_met" in caught.value.message
    # Nothing was written for the refused collection.
    assert [d.donation_id for d in list_donations(store_with_donor)] == ["DON-1"]
    assert store_with_donor.audit_trail("donation", "DON-2") == ()
    # Exactly 84 days later the donor may give again.
    collect_on(store_with_donor, "DON-3", date(2026, 9, 20) + timedelta(days=84))
    assert len(list_donations(store_with_donor)) == 2


def test_platelet_interval_and_whole_blood_independence(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-P1", date(2026, 12, 9), donation_type=PLATELET, volume_ml=300)
    refused(
        "donor_ineligible",
        lambda: collect_on(
            store_with_donor, "DON-P2", date(2026, 12, 20), donation_type=PLATELET, volume_ml=300
        ),
    )
    collect_on(
        store_with_donor, "DON-P3", date(2026, 12, 23), donation_type=PLATELET, volume_ml=300
    )
    facts = history_facts(store_with_donor, "D-1", TODAY)
    assert facts.last_platelet_on == date(2026, 12, 23)
    assert facts.last_whole_blood_on is None
    assert facts.platelet_donations_last_year == 2


def test_double_red_cells_resets_whole_blood_interval(store_with_donor: Store) -> None:
    collect_on(
        store_with_donor,
        "DON-D1",
        date(2026, 12, 1),
        donation_type=DonationType.DOUBLE_RED_CELLS,
        volume_ml=400,
    )
    facts = history_facts(store_with_donor, "D-1", TODAY)
    assert facts.last_whole_blood_on == date(2026, 12, 1)
    refused("donor_ineligible", lambda: collect_on(store_with_donor, "DON-W1", date(2026, 12, 20)))


def test_plasma_does_not_reset_intervals(store_with_donor: Store) -> None:
    collect_on(
        store_with_donor,
        "DON-PL1",
        date(2026, 12, 19),
        donation_type=DonationType.PLASMA_APHERESIS,
        volume_ml=650,
    )
    facts = history_facts(store_with_donor, "D-1", TODAY)
    assert facts.last_whole_blood_on is None
    assert facts.last_platelet_on is None
    collect_on(store_with_donor, "DON-W1", date(2026, 12, 20))


def test_collect_into_session_rules(store_with_donor: Store) -> None:
    open_session(store_with_donor, make_session(capacity=1))
    donation = collect(store_with_donor, session_id="S-1")
    assert donation.session_id == "S-1"
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    refused(
        "session_full", lambda: collect(store_with_donor, "DON-2", donor_id="D-2", session_id="S-1")
    )


def test_collect_session_must_be_open_and_same_day(store_with_donor: Store) -> None:
    SessionStore(store_with_donor).create_session(make_session("S-1"), actor=ACTOR)
    refused("session_not_open", lambda: collect(store_with_donor, session_id="S-1"))
    open_session(store_with_donor, make_session("S-2", day=date(2026, 12, 19)))
    refused("session_date_mismatch", lambda: collect(store_with_donor, session_id="S-2"))
    refused("session_not_found", lambda: collect(store_with_donor, session_id="S-404"))


def test_donation_lifecycle_and_discard_notes(store_with_donor: Store) -> None:
    collect(store_with_donor, notes="collected at drive")
    refused(
        "invalid_donation_transition",
        lambda: transition_donation(
            store_with_donor, "DON-1", DonationStatus.RELEASED, actor=ACTOR
        ),
    )
    quarantined = transition_donation(
        store_with_donor, "DON-1", DonationStatus.QUARANTINED, actor=ACTOR
    )
    assert quarantined.status is DonationStatus.QUARANTINED
    refused(
        "blank_discard_reason",
        lambda: transition_donation(
            store_with_donor, "DON-1", DonationStatus.DISCARDED, actor=ACTOR
        ),
    )
    discarded = transition_donation(
        store_with_donor,
        "DON-1",
        DonationStatus.DISCARDED,
        actor=ACTOR,
        reason="haemolysed sample",
    )
    assert discarded.notes == "collected at drive; discard: haemolysed sample"
    actions = [row["action"] for row in store_with_donor.audit_trail("donation", "DON-1")]
    assert actions == ["donation.collect", "donation.quarantined", "donation.discarded"]
    refused(
        "invalid_donation_transition",
        lambda: transition_donation(
            store_with_donor, "DON-1", DonationStatus.QUARANTINED, actor=ACTOR
        ),
    )


def test_release_path(store_with_donor: Store) -> None:
    collect(store_with_donor)
    transition_donation(store_with_donor, "DON-1", DonationStatus.QUARANTINED, actor=ACTOR)
    released = transition_donation(store_with_donor, "DON-1", DonationStatus.RELEASED, actor=ACTOR)
    assert released.status is DonationStatus.RELEASED
    assert get_donation(store_with_donor, "DON-1").status is DonationStatus.RELEASED
    refused("donation_not_found", lambda: get_donation(store_with_donor, "DON-404"))


def test_list_donations_filters(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-1", date(2026, 9, 1))
    collect_on(store_with_donor, "DON-2", date(2026, 12, 20), donation_type=PLATELET, volume_ml=300)
    transition_donation(store_with_donor, "DON-2", DonationStatus.QUARANTINED, actor=ACTOR)
    assert [d.donation_id for d in list_donations(store_with_donor, donor_id="D-1")] == [
        "DON-1",
        "DON-2",
    ]
    by_status = list_donations(store_with_donor, status=DonationStatus.QUARANTINED)
    assert [d.donation_id for d in by_status] == ["DON-2"]
    by_type = list_donations(store_with_donor, donation_type=WHOLE)
    assert [d.donation_id for d in by_type] == ["DON-1"]
    ranged = list_donations(
        store_with_donor, date_from=date(2026, 12, 1), date_to=date(2026, 12, 31)
    )
    assert [d.donation_id for d in ranged] == ["DON-2"]
    assert list_donations(store_with_donor, donor_id="D-404") == ()
    refused("bad_page", lambda: list_donations(store_with_donor, limit=1001))


def test_donor_history_summary(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-1", date(2026, 9, 1), volume_ml=450)
    collect_on(store_with_donor, "DON-2", date(2026, 12, 20), donation_type=PLATELET, volume_ml=280)
    transition_donation(store_with_donor, "DON-2", DonationStatus.QUARANTINED, actor=ACTOR)
    history = donor_history(store_with_donor, "D-1")
    assert history.total_donations == 2
    assert history.by_type == {"whole_blood": 1, "platelet_apheresis": 1}
    assert history.by_status == {"collected": 1, "quarantined": 1}
    assert history.total_volume_ml == 730
    assert history.last_whole_blood_on == date(2026, 9, 1)
    assert history.last_platelet_on == date(2026, 12, 20)
    assert history.last_donation_at is not None
    assert history.last_donation_at.date() == date(2026, 12, 20)
    refused("donor_not_found", lambda: donor_history(store_with_donor, "D-404"))


def test_donor_history_empty(store_with_donor: Store) -> None:
    history = donor_history(store_with_donor, "D-1")
    assert history.total_donations == 0
    assert history.by_type == {}
    assert history.total_volume_ml == 0
    assert history.last_donation_at is None


def test_collection_totals_grouping(store_with_donor: Store) -> None:
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    collect_on(store_with_donor, "DON-1", date(2026, 12, 18), volume_ml=450)
    collect_on(store_with_donor, "DON-2", date(2026, 12, 19), donor_id="D-2", volume_ml=470)
    collect_on(store_with_donor, "DON-3", date(2026, 12, 20), donation_type=PLATELET, volume_ml=300)
    transition_donation(store_with_donor, "DON-3", DonationStatus.QUARANTINED, actor=ACTOR)
    rows = collection_totals(store_with_donor, date(2026, 12, 1), date(2026, 12, 31))
    assert [(r.donation_type, r.status, r.donations, r.volume_ml) for r in rows] == [
        (PLATELET, DonationStatus.QUARANTINED, 1, 300),
        (WHOLE, DonationStatus.COLLECTED, 2, 920),
    ]
    whole_only = collection_totals(store_with_donor, date(2026, 12, 1), date(2026, 12, 31), WHOLE)
    assert [(r.donations, r.volume_ml) for r in whole_only] == [(2, 920)]
    empty = collection_totals(store_with_donor, date(2026, 1, 1), date(2026, 1, 31))
    assert empty == ()
    refused(
        "bad_date_range",
        lambda: collection_totals(store_with_donor, date(2026, 12, 31), date(2026, 12, 1)),
    )


def test_collect_requires_actor(store_with_donor: Store) -> None:
    refused(
        "blank_actor",
        lambda: collect_donation(
            store_with_donor,
            "DON-1",
            "D-1",
            WHOLE,
            COLLECTED_AT,
            volume_ml=450,
            haemoglobin_g_l=140,
            actor="",
        ),
    )
