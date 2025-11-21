"""Appointment domain: exact capacity, slots, and plan validation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from appointments_helpers import make_plan
from conftest import refused
from veinline.appointments import (
    booking_limit_places,
    capacity_places,
    kind_policy,
    overbook_places,
    place_weight,
    session_capacity,
    slot_capacity,
    slot_starts,
    validate_session_plan,
)
from veinline.donations import DonationType

UTC = timezone.utc


def test_whole_blood_capacity_is_bound_by_nurses_on_a_tie() -> None:
    breakdown = session_capacity(make_plan(), DonationType.WHOLE_BLOOD)
    # 480-minute window: chairs 10*480//45=106, nurses 4*480//20=96,
    # screeners 2*480//10=96; the tie names nurses first.
    assert (breakdown.chair_places, breakdown.nurse_places) == (106, 96)
    assert (breakdown.screener_places, breakdown.capacity) == (96, 96)
    assert breakdown.binding_resource == "nurses"
    assert breakdown.window_minutes == 480 and breakdown.effective_chairs == 10


def test_platelet_capacity_is_bound_by_chairs() -> None:
    breakdown = session_capacity(make_plan(), DonationType.PLATELET_APHERESIS)
    assert (breakdown.chair_places, breakdown.nurse_places) == (53, 64)
    assert breakdown.capacity == 53 and breakdown.binding_resource == "chairs"


def test_medical_officers_cap_usable_chairs() -> None:
    plan = make_plan(chairs=20, medical_officers=1)
    assert plan.effective_chairs == 8
    assert session_capacity(plan, DonationType.WHOLE_BLOOD).chair_places == 85


def test_overbooking_places_floor_against_baseline() -> None:
    plan = make_plan()
    assert capacity_places(plan) == 96
    assert overbook_places(plan) == 9  # floor(96 * 10 / 100)
    assert booking_limit_places(plan) == 105
    assert overbook_places(make_plan(overbook_percent=0)) == 0
    assert booking_limit_places(make_plan(overbook_percent=50)) == 144


def test_place_weights_are_exact_fractions() -> None:
    assert place_weight(DonationType.WHOLE_BLOOD) == Fraction(1)
    assert place_weight(DonationType.PLATELET_APHERESIS) == Fraction(2)
    assert place_weight(DonationType.PLASMA_APHERESIS) == Fraction(4, 3)
    assert place_weight(DonationType.DOUBLE_RED_CELLS) == Fraction(4, 3)


def test_slot_grid_and_per_slot_capacity() -> None:
    slotted = make_plan()
    starts = slot_starts(slotted)
    assert len(starts) == 32
    assert starts[0] == datetime(2027, 1, 11, 9, 0, tzinfo=UTC)
    assert starts[-1] == datetime(2027, 1, 11, 16, 45, tzinfo=UTC)
    # Screeners clear 2*15//10=3 intakes per slot, below 10 chairs.
    assert slot_capacity(slotted) == 3
    assert slot_capacity(make_plan(screeners=30)) == 10


def test_validate_normalises_text_fields() -> None:
    checked = validate_session_plan(make_plan(site_name="  Cairo centre ",
                                              notes="  morning drive "))
    assert checked.site_name == "Cairo centre" and checked.notes == "morning drive"


@pytest.mark.parametrize(("changes", "code"), [
    ({"plan_id": "bad id!"}, "invalid_plan_id"),
    ({"site_name": "   "}, "blank_site_name"),
    ({"actor": ""}, "blank_actor"),
    ({"chairs": 0}, "chairs_out_of_range"),
    ({"nurses": 61}, "nurses_out_of_range"),
    ({"screeners": 0}, "screeners_out_of_range"),
    ({"medical_officers": 21}, "medical_officers_out_of_range"),
    ({"slot_minutes": 4}, "slot_minutes_out_of_range"),
    ({"overbook_percent": 51}, "overbook_percent_out_of_range"),
    ({"session_date": make_plan().session_date + timedelta(days=1)},
     "session_date_mismatch"),
    ({"starts_at": datetime(2027, 1, 11, 9, 0, 30, tzinfo=UTC)},
     "plan_time_not_whole_minute"),
    ({"screeners": 1, "slot_minutes": 5}, "screening_throughput_zero"),
    ({"ends_at": datetime(2027, 1, 11, 9, 15, tzinfo=UTC)}, "window_minutes_out_of_range"),
])
def test_validate_refuses_unusable_plans(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_session_plan(make_plan(**changes)))  # type: ignore[arg-type]


def test_capacity_for_plasma_and_double_red_cell_kinds() -> None:
    plasma = session_capacity(make_plan(), DonationType.PLASMA_APHERESIS)
    # Chairs 10*480//60=80, nurses 4*480//25=76, screeners 96.
    assert (plasma.chair_places, plasma.nurse_places, plasma.capacity) == (80, 76, 76)
    assert plasma.binding_resource == "nurses"
    double = session_capacity(make_plan(), DonationType.DOUBLE_RED_CELLS)
    assert double.capacity == 76 and double.screener_places == 96


def test_capacity_bound_by_screeners_when_intake_is_thin() -> None:
    thin = make_plan(chairs=30, nurses=30, screeners=1, medical_officers=4,
                     slot_minutes=30)
    breakdown = session_capacity(thin, DonationType.WHOLE_BLOOD)
    assert breakdown.screener_places == 48
    assert breakdown.capacity == 48 and breakdown.binding_resource == "screeners"
    assert slot_capacity(thin) == 3  # one screener, 30-minute slots


def test_slot_grid_keeps_partial_final_slot_start() -> None:
    short = make_plan(ends_at=make_plan().starts_at + timedelta(minutes=50))
    starts = slot_starts(short)
    assert [moment.minute for moment in starts] == [0, 15, 30, 45]
    assert short.window_minutes == 50


def test_overbook_places_floor_for_odd_capacities() -> None:
    odd = make_plan(chairs=1, nurses=1, screeners=4, medical_officers=1,
                    ends_at=make_plan().starts_at + timedelta(hours=2),
                    overbook_percent=50)
    assert capacity_places(odd) == 2  # chair-bound: 120//45
    assert overbook_places(odd) == 1
    assert booking_limit_places(odd) == 3
    assert overbook_places(make_plan(overbook_percent=1)) == 0  # floor(96/100)


def test_slot_longer_than_window_is_refused() -> None:
    cramped = make_plan(slot_minutes=60,
                        ends_at=make_plan().starts_at + timedelta(minutes=30))
    refused("slot_exceeds_window", lambda: validate_session_plan(cramped))


def test_kind_policies_publish_minutes_and_intervals() -> None:
    whole = kind_policy(DonationType.WHOLE_BLOOD)
    assert (whole.chair_minutes, whole.nurse_minutes) == (45, 20)
    assert (whole.screener_minutes, whole.interval_days) == (10, 84)
    platelet = kind_policy(DonationType.PLATELET_APHERESIS)
    assert (platelet.chair_minutes, platelet.interval_days) == (90, 14)
    plasma = kind_policy(DonationType.PLASMA_APHERESIS)
    assert (plasma.nurse_minutes, plasma.interval_days) == (25, 28)
    double = kind_policy(DonationType.DOUBLE_RED_CELLS)
    assert (double.chair_minutes, double.interval_days) == (60, 84)
