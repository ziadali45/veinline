"""Persistence for apheresis machines and appointments.

Every rule check for a booking runs inside the same write transaction
as the insert and its audit row, so a refused booking leaves no trace
and a landed one is always audited.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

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
from veinline.donation_store import DonationStore
from veinline.donors import Donor
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository, chosen, page_records
from veinline.timeutil import format_datetime, utc_now


@dataclass(frozen=True)
class MachineUtilisation:
    machine_id: str
    site: str
    day: date
    appointments: int
    booked_minutes: int
    available_minutes: int
    percent: float


_HOLDING = "status IN ('booked', 'checked_in', 'completed')"


class ApheresisStore(Repository):
    """Apheresis scheduling over a shared store."""

    def get_machine(self, machine_id: str) -> ApheresisMachine:
        return self._get("apheresis_machines", machine_id, "machine_not_found", ApheresisMachine)

    def register_machine(self, machine: ApheresisMachine, *, actor: str) -> ApheresisMachine:
        with self._write(actor) as registrar:
            checked = validate_machine(machine)
            if checked.status is not MachineStatus.ACTIVE:
                block("a new machine starts active; move it explicitly",
                      "machine_must_start_active")
            self._require_new("apheresis_machines", checked.machine_id, "duplicate_machine")
            self._insert("apheresis_machines", checked)
            detail = f"{checked.site}: {', '.join(checked.procedures)}"
            self._audit_event(registrar, "apheresis_machine.register", checked.machine_id, detail)
        return checked

    def list_machines(self, *, site: str | None = None, status: MachineStatus | None = None,
                      procedure: Procedure | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[ApheresisMachine, ...]:
        capable = ("EXISTS (SELECT 1 FROM json_each(procedures) WHERE value = ?)",
                   procedure.value if procedure else None)
        candidates: list[tuple[str, object]] = [
            ("lower(site) = lower(?)", site), ("status = ?", status.value if status else None),
            capable,
        ]
        return page_records(self._store, "apheresis_machines", chosen(candidates),
                            "site, machine_id", (limit, offset), record_type=ApheresisMachine)

    def transition_machine(self, machine_id: str, target: MachineStatus, *, actor: str,
                           at: datetime | None = None) -> ApheresisMachine:
        """Move a machine's status; booked machines stay in service.

        Leaving active with future held appointments would strand
        donors, so those bookings must be cancelled or moved first.
        """
        moment = at or utc_now()
        with self._write(actor, moment) as changer:
            current = self.get_machine(machine_id)
            ensure_machine_transition(current.status, target)
            if target is not MachineStatus.ACTIVE:
                held = self._count(
                    "SELECT COUNT(*) FROM apheresis_appointments WHERE machine_id = ?"
                    " AND status IN ('booked', 'checked_in') AND starts_at >= ?",
                    (machine_id, format_datetime(moment)))
                if held:
                    block(f"machine {machine_id} holds {held} upcoming appointments",
                          "machine_has_bookings")
            self._update("apheresis_machines", machine_id, {"status": target.value})
            self._audit_event(changer, f"apheresis_machine.{target.value}", machine_id,
                              f"{current.status.value}->{target.value}")
        return self.get_machine(machine_id)

    def get_appointment(self, appointment_id: str) -> Appointment:
        return self._get("apheresis_appointments", appointment_id, "appointment_not_found",
                         Appointment)

    def _holding(self, column: str, value: str) -> tuple[Appointment, ...]:
        rows = self._query(
            f"SELECT * FROM apheresis_appointments WHERE {column} = ? AND {_HOLDING}"
            " ORDER BY starts_at, appointment_id", (value,))
        return tuple(from_row(Appointment, row) for row in rows)

    def _check_donor_clear(self, donor: Donor, candidate: Appointment,
                           others: tuple[Appointment, ...]) -> None:
        """Deferral and interval clearance for the appointment day."""
        on = candidate.starts_at.date()
        if donor.permanently_deferred:
            block(f"donor {donor.donor_id} is permanently deferred", "donor_permanently_deferred")
        if donor.deferred_until is not None and on < donor.deferred_until:
            block(f"donor {donor.donor_id} is deferred until {donor.deferred_until.isoformat()}",
                  "donor_temporarily_deferred")
        history = DonationStore(self._store).history_facts(donor.donor_id, on)
        plasma_row = self._query_one(
            "SELECT MAX(substr(collected_at, 1, 10)) AS last_plasma FROM donations"
            " WHERE donor_id = ? AND donation_type = 'plasma_apheresis'"
            " AND substr(collected_at, 1, 10) <= ?", (donor.donor_id, on.isoformat()))
        facts = IntervalFacts(
            last_whole_blood_on=history.last_whole_blood_on,
            last_platelet_on=history.last_platelet_on,
            last_plasma_on=(date.fromisoformat(str(plasma_row["last_plasma"]))
                            if plasma_row and plasma_row["last_plasma"] else None),
            platelet_donations_last_year=history.platelet_donations_last_year)
        same = [other for other in others if other.procedure is candidate.procedure]
        gap = interval_days_for(candidate.procedure)
        for neighbour in same:
            if abs((neighbour.starts_at.date() - on).days) < gap:
                code = interval_refusal(candidate.procedure, on, IntervalFacts(
                    last_whole_blood_on=neighbour.starts_at.date(),
                    last_platelet_on=neighbour.starts_at.date(),
                    last_plasma_on=neighbour.starts_at.date()))
                block(f"donor {donor.donor_id} has a {candidate.procedure.value} appointment"
                      f" on {neighbour.starts_at.date().isoformat()} inside the {gap}-day"
                      f" interval", code or "interval_not_met")
        if candidate.procedure is Procedure.PLATELET:
            recent = [o for o in same if on - timedelta(days=365) < o.starts_at.date() <= on]
            facts = IntervalFacts(facts.last_whole_blood_on, facts.last_platelet_on,
                                  facts.last_plasma_on,
                                  facts.platelet_donations_last_year + len(recent))
        refusal = interval_refusal(candidate.procedure, on, facts)
        if refusal:
            block(f"donor {donor.donor_id} does not meet the {candidate.procedure.value}"
                  f" interval on {on.isoformat()}", refusal)

    def book_appointment(self, appointment: Appointment, *, actor: str,
                         now: datetime | None = None) -> Appointment:
        """Book one slot, checking every scheduling rule in one transaction."""
        moment = now or utc_now()
        with self._write(actor, moment) as booker:
            candidate = validate_appointment(appointment)
            if candidate.status is not AppointmentStatus.BOOKED:
                block("a new appointment starts booked", "appointment_must_start_booked")
            self._require_new("apheresis_appointments", candidate.appointment_id,
                              "duplicate_appointment")
            donor = self._store.get_donor(candidate.donor_id)
            machine = self.get_machine(candidate.machine_id)
            if machine.status is not MachineStatus.ACTIVE:
                block(f"machine {machine.machine_id} is {machine.status.value}, not active",
                      "machine_not_active")
            if not machine.supports(candidate.procedure):
                block(f"machine {machine.machine_id} does not support"
                      f" {candidate.procedure.value}", "procedure_not_supported")
            check_booking_horizon(candidate.starts_at, moment)
            for held in self._holding("machine_id", candidate.machine_id):
                if slots_clash(candidate, held):
                    block(f"machine {candidate.machine_id} is held by {held.appointment_id}"
                          f" until {held.buffered_end.isoformat()} with turnover",
                          "slot_conflict")
            donor_held = self._holding("donor_id", candidate.donor_id)
            for held in donor_held:
                if donor_clash(candidate, held):
                    block(f"donor {candidate.donor_id} already has appointment"
                          f" {held.appointment_id} then", "donor_double_booked")
            self._check_donor_clear(donor, candidate, donor_held)
            self._insert("apheresis_appointments", candidate)
            detail = (f"{candidate.donor_id} {candidate.procedure.value}"
                      f" {candidate.starts_at.isoformat()} on {candidate.machine_id}")
            self._audit_event(booker, "apheresis_appointment.book", candidate.appointment_id,
                              detail)
        return candidate

    def _move(self, appointment_id: str, target: AppointmentStatus, *, actor: str,
              at: datetime | None) -> Appointment:
        moment = at or utc_now()
        with self._write(actor, moment) as mover:
            current = self.get_appointment(appointment_id)
            ensure_appointment_transition(current.status, target)
            check_appointment_timing(current, target, moment)
            self._update("apheresis_appointments", appointment_id, {"status": target.value})
            self._audit_event(mover, f"apheresis_appointment.{target.value}", appointment_id,
                              f"{current.status.value}->{target.value} at {moment.isoformat()}")
        return self.get_appointment(appointment_id)

    def cancel_appointment(self, appointment_id: str, *, actor: str,
                           at: datetime | None = None) -> Appointment:
        return self._move(appointment_id, AppointmentStatus.CANCELLED, actor=actor, at=at)

    def check_in_appointment(self, appointment_id: str, *, actor: str,
                             at: datetime | None = None) -> Appointment:
        return self._move(appointment_id, AppointmentStatus.CHECKED_IN, actor=actor, at=at)

    def complete_appointment(self, appointment_id: str, *, actor: str,
                             at: datetime | None = None) -> Appointment:
        return self._move(appointment_id, AppointmentStatus.COMPLETED, actor=actor, at=at)

    def mark_no_show(self, appointment_id: str, *, actor: str,
                     at: datetime | None = None) -> Appointment:
        return self._move(appointment_id, AppointmentStatus.NO_SHOW, actor=actor, at=at)

    def day_schedule(self, day: date, *, machine_id: str | None = None,
                     site: str | None = None) -> tuple[Appointment, ...]:
        """One day's held appointments, optionally for a machine or site."""
        if machine_id is not None:
            self.get_machine(machine_id)
        candidates: list[tuple[str, object]] = [
            ("substr(a.starts_at, 1, 10) = ?", day.isoformat()),
            ("a.machine_id = ?", machine_id), ("lower(m.site) = lower(?)", site),
        ]
        filters = chosen(candidates)
        where = " AND ".join(condition for condition, _ in filters)
        rows = self._query(
            "SELECT a.* FROM apheresis_appointments a"
            " JOIN apheresis_machines m ON m.machine_id = a.machine_id"
            f" WHERE a.{_HOLDING} AND {where} ORDER BY a.starts_at, a.machine_id,"
            " a.appointment_id", tuple(value for _, value in filters))
        return tuple(from_row(Appointment, row) for row in rows)

    def donor_upcoming(self, donor_id: str, *, now: datetime | None = None,
                       limit: int = 100) -> tuple[Appointment, ...]:
        """A donor's booked or checked-in appointments from ``now`` on."""
        self._store.get_donor(donor_id)
        moment = now or utc_now()
        return page_records(
            self._store, "apheresis_appointments",
            [("donor_id = ?", donor_id), ("status IN (?, ?)", ("booked", "checked_in")),
             ("starts_at >= ?", format_datetime(moment))],
            "starts_at, appointment_id", (limit, 0), record_type=Appointment)

    def utilisation(self, day: date, *, machine_id: str | None = None, site: str | None = None,
                    available_minutes: int = 480) -> tuple[MachineUtilisation, ...]:
        """Booked minutes against the available day, per machine.

        Held appointments (booked, checked-in, completed) count their
        procedure minutes; turnover is excluded, so a fully packed
        day can still read under 100 percent.
        """
        utilisation_percent(0, available_minutes)
        machines = ([self.get_machine(machine_id)] if machine_id
                    else list(self.list_machines(site=site, limit=1000)))
        schedule = self.day_schedule(day, site=site)
        rows = []
        for machine in machines:
            mine = [a for a in schedule if a.machine_id == machine.machine_id]
            booked_minutes = sum(a.duration_minutes for a in mine)
            rows.append(MachineUtilisation(
                machine.machine_id, machine.site, day, len(mine), booked_minutes,
                available_minutes, utilisation_percent(booked_minutes, available_minutes)))
        return tuple(rows)
