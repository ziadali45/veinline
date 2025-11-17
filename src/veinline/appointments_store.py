"""Persistence for donor appointments and session plans.

Booking re-derives everything inside one transaction: the donor's
interval eligibility from real donation history, prior attended /
no-show counts from past appointments, and the exact no-show score.
A refused booking (ineligible, or full without a waitlist request)
writes nothing and returns its reasons; a confirmed or waitlisted
booking writes the appointment, its reminder rows, and the audit
row together, so the decision can always be replayed from storage.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline import appointments as appt
from veinline.donations import DonationType
from veinline.donors import Donor
from veinline.failures import block, reject
from veinline.repository import Repository, chosen, page_records
from veinline.retention import DistanceBand
from veinline.timeutil import format_datetime, require_aware
from veinline.validation import ParseableEnum

# Donation types whose last collection starts the booking interval
# for each appointment kind: whole-blood and double-red-cell
# appointments share the red-cell interval either way round.
_RELEVANT_TYPES: dict[DonationType, tuple[DonationType, ...]] = {
    DonationType.WHOLE_BLOOD: (DonationType.WHOLE_BLOOD, DonationType.DOUBLE_RED_CELLS),
    DonationType.DOUBLE_RED_CELLS: (DonationType.WHOLE_BLOOD, DonationType.DOUBLE_RED_CELLS),
    DonationType.PLATELET_APHERESIS: (DonationType.PLATELET_APHERESIS,),
    DonationType.PLASMA_APHERESIS: (DonationType.PLASMA_APHERESIS,),
}


class ReminderStatus(ParseableEnum):
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"  # booking cancelled before sending


@dataclass(frozen=True)
class AppointmentReminder:
    """One scheduled reminder, mirroring ``appointment_reminders``."""

    reminder_id: str
    appointment_id: str
    kind: appt.ReminderKind
    channel: appt.ReminderChannel
    remind_at: datetime
    status: ReminderStatus
    actor: str
    notes: str = ""


@dataclass(frozen=True)
class BookingResult:
    decision: appt.BookingDecision
    eligibility: appt.BookingEligibility
    appointment: appt.Appointment | None
    reminders: tuple[AppointmentReminder, ...] = ()
    waitlist_position: int | None = None

    @property
    def confirmed(self) -> bool:
        return self.decision.outcome is appt.BookingOutcomeKind.CONFIRMED


@dataclass(frozen=True)
class CancelResult:
    cancelled: appt.Appointment
    promoted: tuple[appt.Appointment, ...] = ()


@dataclass(frozen=True)
class AppointmentSummary:
    """One plan's exact position: capacity, load, expectation, queue."""

    plan: appt.SessionPlan
    as_of: datetime
    capacities: tuple[appt.CapacityBreakdown, ...]
    counts: dict[str, int]
    confirmed_weight: Fraction
    remaining_places: Fraction
    expected_attendance: Fraction
    expected_no_shows: Fraction
    utilisation: Fraction | None
    waitlist: tuple[appt.Appointment, ...]
    reminders_due: int

    @property
    def needs_action(self) -> bool:
        """Expected attendance above real places: overbooking bit."""
        return self.expected_attendance > appt.capacity_places(self.plan)


class AppointmentStore(Repository):
    """Session plans and bookings over a shared store."""

    def create_plan(self, plan: appt.SessionPlan, *, actor: str) -> appt.SessionPlan:
        """Plan a session, refusing a site clash with another plan."""
        with self._write(actor) as creator:
            checked = appt.validate_session_plan(replace(plan, actor=creator))
            self._require_new("appointment_session_plans", checked.plan_id,
                              "duplicate_plan")
            clashes = self._query(
                "SELECT plan_id FROM appointment_session_plans"
                " WHERE lower(site_name) = lower(?) AND starts_at < ? AND ? < ends_at",
                (checked.site_name, checked.ends_at.isoformat(),
                 checked.starts_at.isoformat()))
            if clashes:
                block(f"site {checked.site_name} already hosts plan "
                      f"{clashes[0]['plan_id']} then", "plan_overlap")
            self._insert("appointment_session_plans", checked)
            detail = (f"{checked.site_name} {checked.session_date.isoformat()}"
                      f" places={appt.capacity_places(checked)}"
                      f" limit={appt.booking_limit_places(checked)}")
            self._audit_event(creator, "appointment_plan.create", checked.plan_id, detail)
        return checked

    def get_plan(self, plan_id: str) -> appt.SessionPlan:
        return self._get("appointment_session_plans", plan_id, "plan_not_found",
                         appt.SessionPlan)

    def list_plans(self, site_name: str | None = None, date_from: date | None = None,
                   date_to: date | None = None, *, limit: int = 100,
                   offset: int = 0) -> tuple[appt.SessionPlan, ...]:
        candidates: list[tuple[str, object]] = [
            ("lower(site_name) = lower(?)", site_name),
            ("session_date >= ?", date_from.isoformat() if date_from else None),
            ("session_date <= ?", date_to.isoformat() if date_to else None),
        ]
        return page_records(self._store, "appointment_session_plans", chosen(candidates),
                            "session_date, starts_at, plan_id", (limit, offset),
                            record_type=appt.SessionPlan)

    def get_appointment(self, appointment_id: str) -> appt.Appointment:
        return self._get("donor_appointments", appointment_id, "appointment_not_found",
                         appt.Appointment)

    def plan_appointments(self, plan_id: str) -> tuple[appt.Appointment, ...]:
        return self._query_records(
            appt.Appointment, "SELECT * FROM donor_appointments WHERE plan_id = ?"
            " ORDER BY starts_at, appointment_id", (plan_id,))

    def list_appointments(self, plan_id: str | None = None, donor_id: str | None = None,
                          status: appt.AppointmentStatus | None = None, *,
                          limit: int = 100, offset: int = 0) -> tuple[appt.Appointment, ...]:
        return self._page("donor_appointments",
                          {"plan_id": plan_id, "donor_id": donor_id, "status": status},
                          "starts_at, appointment_id", appt.Appointment,
                          limit=limit, offset=offset)

    def _last_relevant_on(self, donor_id: str, kind: DonationType,
                          on: date) -> date | None:
        types = _RELEVANT_TYPES[kind]
        marks = ", ".join("?" for _ in types)
        row = self._query_one(
            "SELECT MAX(substr(collected_at, 1, 10)) AS last_on FROM donations"
            f" WHERE donor_id = ? AND donation_type IN ({marks})"
            " AND substr(collected_at, 1, 10) <= ?",
            (donor_id, *(item.value for item in types), on.isoformat()))
        return date.fromisoformat(row["last_on"]) if row and row["last_on"] else None

    def _platelets_last_year(self, donor_id: str, on: date) -> int:
        window_start = (on - timedelta(days=365)).isoformat()
        return self._count(
            "SELECT COUNT(*) FROM donations WHERE donor_id = ?"
            " AND donation_type = ? AND substr(collected_at, 1, 10) > ?"
            " AND substr(collected_at, 1, 10) <= ?",
            (donor_id, DonationType.PLATELET_APHERESIS.value, window_start,
             on.isoformat()))

    def _prior_counts(self, donor_id: str) -> tuple[int, int, bool]:
        counts_row = self._query_one(
            "SELECT SUM(status = 'no_show') AS no_shows,"
            " SUM(status = 'attended') AS attended FROM donor_appointments"
            " WHERE donor_id = ?", (donor_id,))
        donations = self._count_where("donations", "donor_id", donor_id)
        no_shows = int(counts_row["no_shows"] or 0) if counts_row else 0
        attended = int(counts_row["attended"] or 0) if counts_row else 0
        return no_shows, attended, donations == 0

    def _eligibility(self, donor: Donor, kind: DonationType,
                     on: date) -> appt.BookingEligibility:
        """Interval eligibility from the donor's real donation history."""
        return appt.check_booking_eligibility(
            donor, kind, on=on,
            last_relevant_on=self._last_relevant_on(donor.donor_id, kind, on),
            platelet_donations_last_year=self._platelets_last_year(donor.donor_id, on))

    def _refuse_double_booking(self, donor_id: str, plan_id: str,
                               candidate: appt.Appointment) -> None:
        active = self._query_records(
            appt.Appointment, "SELECT * FROM donor_appointments WHERE donor_id = ?"
            " AND status IN ('booked', 'waitlisted')", (donor_id,))
        for other in active:
            if other.plan_id == plan_id:
                block(f"donor {donor_id} already holds {other.appointment_id} "
                      f"in plan {plan_id}", "duplicate_active_appointment")
            if other.starts_at < candidate.ends_at and candidate.starts_at < other.ends_at:
                block(f"donor {donor_id} already holds {other.appointment_id} then",
                      "donor_double_booked")

    def book(self, *, appointment_id: str, plan_id: str, donor_id: str,
             kind: DonationType, starts_at: datetime, booked_at: datetime,
             distance_band: DistanceBand, reminder_channel: appt.ReminderChannel,
             allow_waitlist: bool, actor: str, notes: str = "") -> BookingResult:
        """Book one donor, or return the refusal with every reason."""
        require_aware(booked_at)
        with self._write(actor) as booker:
            plan = self.get_plan(plan_id)
            donor = self._store.get_donor(donor_id)
            self._require_new("donor_appointments", appointment_id,
                              "duplicate_appointment")
            if starts_at not in appt.slot_starts(plan):
                reject(f"{starts_at.isoformat()} is not a slot start in plan {plan_id}",
                       "start_not_on_slot_grid")
            candidate = self._candidate(
                appointment_id=appointment_id, plan=plan, donor_id=donor_id, kind=kind,
                starts_at=starts_at, booked_at=booked_at, distance_band=distance_band,
                channel=reminder_channel, actor=booker, notes=notes)
            if candidate.ends_at > plan.ends_at:
                reject("appointment would end after the session window",
                       "appointment_ends_after_session")
            self._refuse_double_booking(donor_id, plan_id, candidate)
            eligibility = self._eligibility(donor, kind, starts_at.date())
            decision = appt.decide_booking(plan, self.plan_appointments(plan_id),
                                           candidate, eligibility,
                                           allow_waitlist=allow_waitlist)
            if decision.outcome is appt.BookingOutcomeKind.REFUSED:
                return BookingResult(decision, eligibility, None)
            confirmed = decision.outcome is appt.BookingOutcomeKind.CONFIRMED
            status = (appt.AppointmentStatus.BOOKED if confirmed
                      else appt.AppointmentStatus.WAITLISTED)
            stored = replace(candidate, status=status)
            self._insert("donor_appointments", stored)
            reminders = self._schedule_reminders(stored, booker)
            detail = (f"{donor_id} {kind.value} score={stored.no_show_score}"
                      f" reasons={','.join(decision.reason_codes) or 'none'}")
            self._audit_event(booker, f"appointment.{status.value}", appointment_id,
                              detail)
            position = appt.waitlist_position(self.plan_appointments(plan_id),
                                              appointment_id)
            return BookingResult(decision, eligibility, stored, reminders, position)

    def _candidate(self, *, appointment_id: str, plan: appt.SessionPlan, donor_id: str,
                   kind: DonationType, starts_at: datetime, booked_at: datetime,
                   distance_band: DistanceBand, channel: appt.ReminderChannel,
                   actor: str, notes: str) -> appt.Appointment:
        no_shows, attended, first_time = self._prior_counts(donor_id)
        lead_days = appt.lead_days_between(booked_at, starts_at)
        assessed = appt.assess_no_show(
            prior_no_shows=no_shows, prior_attended=attended, first_time=first_time,
            lead_days=lead_days, distance_band=distance_band, reminder_channel=channel,
            starts_at=starts_at)
        return appt.validate_appointment(appt.Appointment(
            appointment_id=appointment_id, plan_id=plan.plan_id, donor_id=donor_id,
            kind=kind, starts_at=starts_at, booked_at=booked_at,
            status=appt.AppointmentStatus.BOOKED, distance_band=distance_band,
            reminder_channel=channel, lead_days=lead_days, prior_no_shows=no_shows,
            prior_attended=attended, first_time=first_time,
            no_show_score=assessed.score, actor=actor, notes=notes))

    def _schedule_reminders(self, stored: appt.Appointment,
                            actor: str) -> tuple[AppointmentReminder, ...]:
        slots = appt.reminder_schedule(stored.booked_at, stored.starts_at,
                                       stored.reminder_channel, stored.no_show_score)
        reminders = tuple(AppointmentReminder(
            reminder_id=f"{stored.appointment_id}-R{index}",
            appointment_id=stored.appointment_id, kind=slot.kind, channel=slot.channel,
            remind_at=slot.remind_at, status=ReminderStatus.SCHEDULED, actor=actor)
            for index, slot in enumerate(slots, start=1))
        for reminder in reminders:
            self._insert("appointment_reminders", reminder)
        return reminders

    def cancel(self, appointment_id: str, *, actor: str) -> CancelResult:
        """Cancel a booking and promote the waitlist into freed places.

        Promotion rescans from the head of the queue after each
        promotion, rechecking interval eligibility at promotion time;
        a donor who no longer fits or is no longer eligible keeps
        their place and does not block later donors who do fit.
        """
        with self._write(actor) as changer:
            current = self.get_appointment(appointment_id)
            appt.ensure_appointment_transition(current.status,
                                               appt.AppointmentStatus.CANCELLED)
            self._update("donor_appointments", appointment_id,
                         {"status": appt.AppointmentStatus.CANCELLED.value})
            self._execute(
                "UPDATE appointment_reminders SET status = ?"
                " WHERE appointment_id = ? AND status = ?",
                (ReminderStatus.CANCELLED.value, appointment_id,
                 ReminderStatus.SCHEDULED.value))
            self._audit_event(changer, "appointment.cancelled", appointment_id,
                              f"{current.donor_id} was {current.status.value}")
            promoted = (self._promote(current.plan_id, changer)
                        if current.status is appt.AppointmentStatus.BOOKED else ())
        return CancelResult(self.get_appointment(appointment_id), promoted)

    def _promote(self, plan_id: str, actor: str) -> tuple[appt.Appointment, ...]:
        session_plan = self.get_plan(plan_id)
        promoted: list[appt.Appointment] = []
        while True:
            current_bookings = self.plan_appointments(plan_id)
            chosen_one: appt.Appointment | None = None
            for candidate in appt.waitlist_order(current_bookings):
                donor = self._store.get_donor(candidate.donor_id)
                eligibility = self._eligibility(donor, candidate.kind,
                                                candidate.starts_at.date())
                decision = appt.decide_booking(session_plan, current_bookings, candidate,
                                               eligibility, allow_waitlist=False)
                if decision.outcome is appt.BookingOutcomeKind.CONFIRMED:
                    chosen_one = candidate
                    break
            if chosen_one is None:
                return tuple(promoted)
            self._update("donor_appointments", chosen_one.appointment_id,
                         {"status": appt.AppointmentStatus.BOOKED.value})
            self._audit_event(actor, "appointment.promoted", chosen_one.appointment_id,
                              f"{chosen_one.donor_id} from waitlist")
            promoted.append(self.get_appointment(chosen_one.appointment_id))

    def mark_outcome(self, appointment_id: str, target: appt.AppointmentStatus,
                     *, actor: str) -> appt.Appointment:
        """Record attended/no-show; feeds future no-show history."""
        if target not in (appt.AppointmentStatus.ATTENDED,
                          appt.AppointmentStatus.NO_SHOW):
            reject(f"outcome must be attended or no_show, not {target.value}",
                   "bad_appointment_outcome")
        with self._write(actor) as recorder:
            existing = self.get_appointment(appointment_id)
            appt.ensure_appointment_transition(existing.status, target)
            self._update("donor_appointments", appointment_id, {"status": target.value})
            self._audit_event(recorder, f"appointment.{target.value}", appointment_id,
                              existing.donor_id)
        return self.get_appointment(appointment_id)

    def list_reminders(self, appointment_id: str | None = None,
                       status: ReminderStatus | None = None,
                       due_before: datetime | None = None, *, limit: int = 100,
                       offset: int = 0) -> tuple[AppointmentReminder, ...]:
        filters: list[tuple[str, object]] = [
            ("appointment_id = ?", appointment_id),
            ("status = ?", status.value if status else None),
            ("remind_at <= ?", format_datetime(due_before) if due_before else None),
        ]
        return page_records(self._store, "appointment_reminders", chosen(filters),
                            "remind_at, reminder_id", (limit, offset),
                            record_type=AppointmentReminder)

    def summary(self, plan_id: str, *, as_of: datetime) -> AppointmentSummary:
        require_aware(as_of)
        planned = self.get_plan(plan_id)
        appointments = self.plan_appointments(plan_id)
        counts: dict[str, int] = {}
        for item in appointments:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        weight = appt.confirmed_weight(appointments)
        places = appt.capacity_places(planned)
        due = self._count(
            "SELECT COUNT(*) FROM appointment_reminders r"
            " JOIN donor_appointments a ON a.appointment_id = r.appointment_id"
            " WHERE a.plan_id = ? AND r.status = ? AND r.remind_at <= ?",
            (plan_id, ReminderStatus.SCHEDULED.value, format_datetime(as_of)))
        return AppointmentSummary(
            plan=planned, as_of=as_of,
            capacities=tuple(appt.session_capacity(planned, kind) for kind in DonationType),
            counts=counts, confirmed_weight=weight,
            remaining_places=appt.remaining_places(planned, appointments),
            expected_attendance=appt.expected_attendance(appointments),
            expected_no_shows=appt.expected_no_shows(appointments),
            utilisation=weight / places if places else None,
            waitlist=appt.waitlist_order(appointments), reminders_due=due)
