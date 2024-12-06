"""Apheresis repository: machines, booking rules, lifecycle, reports."""

from __future__ import annotations

from datetime import timedelta

from apheresis_helpers import NOW, START, book, make_machine, register
from conftest import ACTOR, TODAY, make_donor, refused, seed_donation
from veinline.apheresis import AppointmentStatus, MachineStatus, Procedure
from veinline.apheresis_store import ApheresisStore
from veinline.store import Store


def test_register_and_get_machine(store: Store) -> None:
    created = register(store)
    assert ApheresisStore(store).get_machine("APH-1") == created
    trail = store.audit_trail("apheresis_machine", "APH-1")
    assert [(row["action"], row["actor"]) for row in trail] == [
        ("apheresis_machine.register", ACTOR)]
    assert trail[0]["detail"] == "North Hall: platelet, plasma"


def test_register_machine_refusals(store: Store) -> None:
    register(store)
    refused("duplicate_machine", lambda: register(store, site="South Hall"))
    refused("machine_must_start_active",
            lambda: register(store, "APH-2", status=MachineStatus.MAINTENANCE))
    refused("blank_actor",
            lambda: ApheresisStore(store).register_machine(make_machine("APH-3"), actor=" "))
    refused("machine_not_found", lambda: ApheresisStore(store).get_machine("APH-404"))


def test_list_machines_filters(store: Store) -> None:
    register(store)
    register(store, "APH-2", site="South Hall", procedures=("red_cell_exchange",))
    register(store, "APH-3", procedures=("plasma",))
    apheresis = ApheresisStore(store)
    ApheresisStore(store).transition_machine("APH-3", MachineStatus.MAINTENANCE, actor=ACTOR)
    assert [m.machine_id for m in apheresis.list_machines()] == ["APH-1", "APH-3", "APH-2"]
    assert [m.machine_id for m in apheresis.list_machines(site="north hall")] == ["APH-1", "APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(procedure=Procedure.PLASMA)] == [
        "APH-1", "APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(
        status=MachineStatus.MAINTENANCE)] == ["APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(limit=1, offset=2)] == ["APH-2"]
    refused("bad_page", lambda: apheresis.list_machines(limit=0))


def test_book_appointment_and_audit(store_with_donor: Store) -> None:
    register(store_with_donor)
    booked = book(store_with_donor)
    assert ApheresisStore(store_with_donor).get_appointment("APT-1") == booked
    trail = store_with_donor.audit_trail("apheresis_appointment", "APT-1")
    assert [row["action"] for row in trail] == ["apheresis_appointment.book"]
    assert "D-1 platelet" in trail[0]["detail"]


def test_booking_refuses_unknowns_and_inactive_machine(store_with_donor: Store) -> None:
    register(store_with_donor)
    refused("duplicate_appointment", lambda: (book(store_with_donor), book(store_with_donor)))
    refused("donor_not_found", lambda: book(store_with_donor, "APT-2", donor_id="D-404"))
    refused("machine_not_found", lambda: book(store_with_donor, "APT-3", machine_id="APH-404"))
    refused("procedure_not_supported",
            lambda: book(store_with_donor, "APT-4", procedure=Procedure.RED_CELL_EXCHANGE))
    refused("machine_has_bookings", lambda: ApheresisStore(store_with_donor).transition_machine(
        "APH-1", MachineStatus.MAINTENANCE, actor=ACTOR, at=NOW))
    register(store_with_donor, "APH-2")
    ApheresisStore(store_with_donor).transition_machine(
        "APH-2", MachineStatus.MAINTENANCE, actor=ACTOR, at=NOW)
    refused("machine_not_active", lambda: book(store_with_donor, "APT-5", machine_id="APH-2"))


def test_booking_slot_conflict_includes_turnover(store_with_donor: Store) -> None:
    register(store_with_donor)
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    book(store_with_donor)
    inside = START + timedelta(minutes=105)
    refused("slot_conflict",
            lambda: book(store_with_donor, "APT-2", donor_id="D-2", starts_at=inside))
    clear = START + timedelta(minutes=120)
    assert book(store_with_donor, "APT-3", donor_id="D-2", starts_at=clear).starts_at == clear


def test_booking_donor_double_booked_across_machines(store_with_donor: Store) -> None:
    register(store_with_donor)
    register(store_with_donor, "APH-2")
    book(store_with_donor)
    overlap = START + timedelta(minutes=30)
    refused("donor_double_booked",
            lambda: book(store_with_donor, "APT-2", machine_id="APH-2",
                         procedure=Procedure.PLASMA, starts_at=overlap))


def test_booking_horizon_and_start_status(store_with_donor: Store) -> None:
    register(store_with_donor)
    refused("appointment_in_past",
            lambda: book(store_with_donor, starts_at=NOW - timedelta(hours=1)))
    refused("beyond_booking_horizon",
            lambda: book(store_with_donor, "APT-2", starts_at=NOW + timedelta(days=91)))
    refused("appointment_must_start_booked",
            lambda: book(store_with_donor, "APT-3", status=AppointmentStatus.CHECKED_IN))


def test_booking_interval_against_last_donations(store_with_donor: Store) -> None:
    register(store_with_donor, procedures=("platelet", "plasma", "red_cell_exchange"))
    seed_donation(store_with_donor, "DON-P", donation_type="platelet_apheresis",
                  collected_at=NOW - timedelta(days=5), volume_ml=300)
    refused("platelet_interval_not_met", lambda: book(store_with_donor))
    seed_donation(store_with_donor, "DON-PL", donation_type="plasma_apheresis",
                  collected_at=NOW - timedelta(days=3), volume_ml=650)
    refused("plasma_interval_not_met",
            lambda: book(store_with_donor, "APT-2", procedure=Procedure.PLASMA))
    seed_donation(store_with_donor, "DON-W", donation_type="whole_blood",
                  collected_at=NOW - timedelta(days=30))
    refused("whole_blood_interval_not_met",
            lambda: book(store_with_donor, "APT-3", procedure=Procedure.RED_CELL_EXCHANGE))


def test_booking_interval_against_booked_neighbour(store_with_donor: Store) -> None:
    register(store_with_donor)
    book(store_with_donor, starts_at=START + timedelta(days=10))
    refused("platelet_interval_not_met", lambda: book(store_with_donor, "APT-2"))
    later = START + timedelta(days=24)
    assert book(store_with_donor, "APT-3", starts_at=later).starts_at == later


def test_appointment_lifecycle_and_audit(store_with_donor: Store) -> None:
    register(store_with_donor)
    book(store_with_donor)
    apheresis = ApheresisStore(store_with_donor)
    refused("invalid_apheresis_appointment_transition",
            lambda: apheresis.complete_appointment("APT-1", actor=ACTOR, at=START))
    refused("check_in_too_early",
            lambda: apheresis.check_in_appointment("APT-1", actor=ACTOR, at=NOW))
    checked = apheresis.check_in_appointment("APT-1", actor=ACTOR, at=START)
    assert checked.status is AppointmentStatus.CHECKED_IN
    done = apheresis.complete_appointment("APT-1", actor=ACTOR, at=START + timedelta(hours=2))
    assert done.status is AppointmentStatus.COMPLETED
    actions = [row["action"] for row in store_with_donor.audit_trail("apheresis_appointment",
                                                                     "APT-1")]
    assert actions == ["apheresis_appointment.book", "apheresis_appointment.checked_in",
                       "apheresis_appointment.completed"]


def test_cancel_window_and_slot_freed(store_with_donor: Store) -> None:
    register(store_with_donor)
    book(store_with_donor)
    apheresis = ApheresisStore(store_with_donor)
    refused("cancellation_window_closed",
            lambda: apheresis.cancel_appointment("APT-1", actor=ACTOR,
                                                 at=START - timedelta(hours=2)))
    cancelled = apheresis.cancel_appointment("APT-1", actor=ACTOR, at=NOW)
    assert cancelled.status is AppointmentStatus.CANCELLED
    assert book(store_with_donor, "APT-2").appointment_id == "APT-2"


def test_no_show_timing_and_unknown(store_with_donor: Store) -> None:
    register(store_with_donor)
    book(store_with_donor)
    apheresis = ApheresisStore(store_with_donor)
    refused("no_show_before_start",
            lambda: apheresis.mark_no_show("APT-1", actor=ACTOR, at=NOW))
    assert apheresis.mark_no_show("APT-1", actor=ACTOR, at=START).status is (
        AppointmentStatus.NO_SHOW)
    refused("appointment_not_found",
            lambda: apheresis.cancel_appointment("APT-404", actor=ACTOR, at=NOW))
    refused("blank_actor", lambda: apheresis.mark_no_show("APT-1", actor="", at=START))


def test_booking_refuses_deferred_donor(store_with_donor: Store) -> None:
    register(store_with_donor)
    store_with_donor.execute(
        "UPDATE donors SET deferred_until = '2027-01-15', deferral_reason = 'travel'"
        " WHERE donor_id = 'D-1'")
    refused("donor_temporarily_deferred", lambda: book(store_with_donor))
    store_with_donor.execute(
        "UPDATE donors SET permanently_deferred = 1 WHERE donor_id = 'D-1'")
    refused("donor_permanently_deferred", lambda: book(store_with_donor, "APT-2"))


def test_day_schedule_scopes_and_excludes_cancelled(store_with_donor: Store) -> None:
    register(store_with_donor)
    register(store_with_donor, "APH-2", site="South Hall")
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    book(store_with_donor)
    book(store_with_donor, "APT-2", donor_id="D-2", machine_id="APH-2",
         procedure=Procedure.PLASMA)
    book(store_with_donor, "APT-3", donor_id="D-2", starts_at=START + timedelta(days=1))
    apheresis = ApheresisStore(store_with_donor)
    day = START.date()
    assert [a.appointment_id for a in apheresis.day_schedule(day)] == ["APT-1", "APT-2"]
    assert [a.appointment_id for a in apheresis.day_schedule(day, site="south hall")] == ["APT-2"]
    assert [a.appointment_id for a in apheresis.day_schedule(day, machine_id="APH-1")] == ["APT-1"]
    apheresis.cancel_appointment("APT-1", actor=ACTOR, at=NOW)
    assert [a.appointment_id for a in apheresis.day_schedule(day)] == ["APT-2"]
    refused("machine_not_found", lambda: apheresis.day_schedule(day, machine_id="APH-404"))


def test_donor_upcoming_from_now(store_with_donor: Store) -> None:
    register(store_with_donor)
    book(store_with_donor, starts_at=START + timedelta(days=14))
    book(store_with_donor, "APT-2")
    apheresis = ApheresisStore(store_with_donor)
    assert [a.appointment_id for a in apheresis.donor_upcoming("D-1", now=NOW)] == ["APT-2",
                                                                                    "APT-1"]
    assert [a.appointment_id for a in apheresis.donor_upcoming(
        "D-1", now=START + timedelta(days=1))] == ["APT-1"]
    refused("donor_not_found", lambda: apheresis.donor_upcoming("D-404", now=NOW))


def test_utilisation_per_machine(store_with_donor: Store) -> None:
    register(store_with_donor)
    register(store_with_donor, "APH-2", site="South Hall")
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    book(store_with_donor)
    book(store_with_donor, "APT-2", donor_id="D-2", starts_at=START + timedelta(hours=2),
         procedure=Procedure.PLASMA)
    apheresis = ApheresisStore(store_with_donor)
    rows = apheresis.utilisation(START.date())
    assert [(r.machine_id, r.appointments, r.booked_minutes, r.percent) for r in rows] == [
        ("APH-1", 2, 150, 31.2), ("APH-2", 0, 0, 0.0)]
    single = apheresis.utilisation(START.date(), machine_id="APH-1", available_minutes=300)
    assert single[0].percent == 50.0 and single[0].available_minutes == 300
    assert [r.machine_id for r in apheresis.utilisation(START.date(), site="South Hall")] == [
        "APH-2"]
    refused("bad_available_minutes",
            lambda: apheresis.utilisation(START.date(), available_minutes=0))
    refused("machine_not_found",
            lambda: apheresis.utilisation(START.date(), machine_id="APH-404"))
