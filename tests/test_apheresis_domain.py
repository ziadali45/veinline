"""Apheresis domain rules: validation, buffers, timing, intervals."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import NOW, refused
from veinline.apheresis import (
    ApheresisMachine,
    Appointment,
    AppointmentStatus,
    IntervalFacts,
    MachineStatus,
    Procedure,
    check_appointment_timing,
    check_booking_horizon,
    donor_clash,
    ensure_appointment_transition,
    ensure_machine_transition,
    interval_days_for,
    interval_refusal,
    slots_clash,
    utilisation_percent,
    validate_appointment,
    validate_machine,
)

START = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)


def appt(starts_at: datetime = START, procedure: Procedure = Procedure.PLATELET,
         **kwargs: object) -> Appointment:
    base = Appointment("APT-1", "D-1", "APH-1", procedure, starts_at,
                       procedure.duration_minutes)
    return replace(base, **kwargs)  # type: ignore[arg-type]


def test_procedure_durations_and_parse_spellings() -> None:
    assert [p.duration_minutes for p in Procedure] == [90, 60, 120]
    assert Procedure.parse("red-cell-exchange") is Procedure.RED_CELL_EXCHANGE
    refused("unknown_procedure", lambda: Procedure.parse("whole-blood"))


def test_validate_machine_normalises_and_refuses_bad_procedures() -> None:
    machine = validate_machine(ApheresisMachine(" APH-1 ", " North ", ("platelet", "plasma")))
    assert (machine.machine_id, machine.site) == ("APH-1", "North")
    assert machine.supports(Procedure.PLASMA) and not machine.supports(Procedure.RED_CELL_EXCHANGE)
    refused("no_procedures", lambda: validate_machine(ApheresisMachine("M-1", "North", ())))
    refused("duplicate_procedure",
            lambda: validate_machine(ApheresisMachine("M-1", "North", ("plasma", "plasma"))))
    refused("invalid_machine_id",
            lambda: validate_machine(ApheresisMachine("M 1", "North", ("plasma",))))


def test_validate_appointment_duration_midnight_and_naive() -> None:
    checked = validate_appointment(appt())
    assert checked.ends_at == START + timedelta(minutes=90)
    assert checked.buffered_end == START + timedelta(minutes=120)
    refused("duration_mismatch", lambda: validate_appointment(appt(duration_minutes=45)))
    late = START.replace(hour=23, minute=30)
    refused("appointment_crosses_midnight", lambda: validate_appointment(appt(late)))
    refused("naive_datetime",
            lambda: validate_appointment(appt(START.replace(tzinfo=None))))


def test_transition_tables() -> None:
    ensure_machine_transition(MachineStatus.ACTIVE, MachineStatus.MAINTENANCE)
    ensure_machine_transition(MachineStatus.MAINTENANCE, MachineStatus.ACTIVE)
    refused("invalid_apheresis_machine_transition",
            lambda: ensure_machine_transition(MachineStatus.RETIRED, MachineStatus.ACTIVE))
    ensure_appointment_transition(AppointmentStatus.BOOKED, AppointmentStatus.CHECKED_IN)
    ensure_appointment_transition(AppointmentStatus.CHECKED_IN, AppointmentStatus.COMPLETED)
    for target in (AppointmentStatus.COMPLETED, AppointmentStatus.BOOKED):
        refused("invalid_apheresis_appointment_transition",
                lambda t=target: ensure_appointment_transition(AppointmentStatus.BOOKED, t))
    assert AppointmentStatus.COMPLETED.holds_slot
    assert not AppointmentStatus.NO_SHOW.holds_slot


def test_buffered_slot_clash_boundaries() -> None:
    first = appt()
    inside_buffer = appt(START + timedelta(minutes=105))
    at_buffer_end = appt(START + timedelta(minutes=120))
    before = appt(START - timedelta(minutes=120), Procedure.PLASMA)
    assert slots_clash(first, inside_buffer)
    assert not slots_clash(first, at_buffer_end)
    # A plasma run ending 30 minutes before, buffer included, is clear.
    assert not slots_clash(before, first)
    assert slots_clash(before, appt(START - timedelta(minutes=45)))
    assert donor_clash(first, appt(START + timedelta(minutes=89)))
    assert not donor_clash(first, appt(START + timedelta(minutes=90)))


def test_booking_horizon_boundaries() -> None:
    check_booking_horizon(NOW, NOW)
    check_booking_horizon(NOW + timedelta(days=90), NOW)
    refused("appointment_in_past",
            lambda: check_booking_horizon(NOW - timedelta(minutes=1), NOW))
    refused("beyond_booking_horizon",
            lambda: check_booking_horizon(NOW + timedelta(days=90, minutes=1), NOW))


@pytest.mark.parametrize(("target", "at", "code"), [
    (AppointmentStatus.CANCELLED, START - timedelta(hours=3), "cancellation_window_closed"),
    (AppointmentStatus.CHECKED_IN, START - timedelta(hours=2), "check_in_too_early"),
    (AppointmentStatus.CHECKED_IN, START + timedelta(hours=2), "check_in_too_late"),
    (AppointmentStatus.COMPLETED, START - timedelta(minutes=1), "complete_before_start"),
    (AppointmentStatus.NO_SHOW, START - timedelta(minutes=1), "no_show_before_start"),
])
def test_timing_guards_refuse(target: AppointmentStatus, at: datetime, code: str) -> None:
    refused(code, lambda: check_appointment_timing(appt(), target, at))


def test_timing_guards_accept_boundaries() -> None:
    check_appointment_timing(appt(), AppointmentStatus.CANCELLED, START - timedelta(hours=4))
    check_appointment_timing(appt(), AppointmentStatus.CHECKED_IN, START - timedelta(minutes=60))
    check_appointment_timing(appt(), AppointmentStatus.COMPLETED, START)
    check_appointment_timing(appt(), AppointmentStatus.NO_SHOW, START)


def test_interval_refusals_reuse_policy() -> None:
    on = date(2026, 12, 25)
    platelet = IntervalFacts(last_platelet_on=date(2026, 12, 20))
    assert interval_refusal(Procedure.PLATELET, on, platelet) == "platelet_interval_not_met"
    assert interval_refusal(Procedure.PLATELET, date(2027, 1, 3), platelet) is None
    capped = IntervalFacts(platelet_donations_last_year=24)
    assert interval_refusal(Procedure.PLATELET, on, capped) == "platelet_annual_limit_reached"
    plasma = IntervalFacts(last_plasma_on=date(2026, 12, 22))
    assert interval_refusal(Procedure.PLASMA, on, plasma) == "plasma_interval_not_met"
    assert interval_refusal(Procedure.PLASMA, date(2026, 12, 29), plasma) is None
    whole = IntervalFacts(last_whole_blood_on=date(2026, 11, 1))
    exchange = Procedure.RED_CELL_EXCHANGE
    assert interval_refusal(exchange, on, whole) == "whole_blood_interval_not_met"
    assert interval_refusal(Procedure.PLATELET, on, whole) is None
    assert [interval_days_for(p) for p in Procedure] == [14, 7, 84]


def test_utilisation_percent() -> None:
    assert utilisation_percent(120, 480) == 25.0
    assert utilisation_percent(0, 480) == 0.0
    refused("bad_available_minutes", lambda: utilisation_percent(10, 0))
    refused("negative_booked_minutes", lambda: utilisation_percent(-1, 480))
