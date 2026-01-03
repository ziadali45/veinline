"""Persistence for the donor iron programme.

Enrolment and dispensing writes run their rule checks inside the
same transaction as the insert and its audit row, under a non-blank
actor. Summaries derive adherence, ferritin response, deferral
effectiveness, and cost from the stored rows on read, so the numbers
always replay from the same enrolments, packs, ferritin results,
and assessments that produced them.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline import iron_program as ip
from veinline.failures import block
from veinline.ferritin import FerritinResult
from veinline.repository import Repository
from veinline.timeutil import utc_now


class IronProgramStore(Repository):
    """Iron programme enrolments and dispensing over a shared store."""

    def enrol(self, enrolment: ip.ProgrammeEnrolment, *, donations_last_year: int,
              actor: str, today: date | None = None) -> ip.ProgrammeEnrolment:
        """Enrol one eligible donor; courses for a donor never overlap."""
        with self._write(actor) as recorder:
            donor = self._store.get_donor(enrolment.donor_id.strip())
            stored = ip.validate_enrolment(replace(enrolment, actor=recorder), donor.sex,
                                           donations_last_year=donations_last_year,
                                           today=today or utc_now().date())
            self._require_new("iron_program_enrolments", stored.enrolment_id,
                              "duplicate_iron_program_enrolment")
            for existing in self._donor_enrolments(stored.donor_id):
                overlap = (existing.enrolled_on <= stored.ends_on
                           and stored.enrolled_on <= existing.ends_on)
                if overlap:
                    block(f"donor {stored.donor_id} already has iron programme course "
                          f"{existing.enrolment_id} running "
                          f"{existing.enrolled_on.isoformat()}..{existing.ends_on.isoformat()}",
                          "iron_program_course_overlap")
            self._insert("iron_program_enrolments", stored)
            self._audit_event(recorder, "iron_program.enrol", stored.enrolment_id,
                              f"{stored.donor_id} {stored.baseline_status.value} ferritin "
                              f"{stored.baseline_ferritin_ng_ml} ng/mL, "
                              f"{stored.preparation.value} {stored.elemental_iron_mg}mg "
                              f"x{stored.doses_per_week}/week for {stored.duration_days}d "
                              f"from {stored.enrolled_on.isoformat()}, planned cost "
                              f"{stored.planned_cost_minor} minor")
        return stored

    def get_enrolment(self, enrolment_id: str) -> ip.ProgrammeEnrolment:
        return self._get("iron_program_enrolments", enrolment_id.strip(),
                         "iron_program_enrolment_not_found", ip.ProgrammeEnrolment)

    def _donor_enrolments(self, donor_id: str) -> tuple[ip.ProgrammeEnrolment, ...]:
        return self._query_records(
            ip.ProgrammeEnrolment,
            "SELECT * FROM iron_program_enrolments WHERE donor_id = ?"
            " ORDER BY enrolled_on, enrolment_id", (donor_id,))

    def list_enrolments(self, donor_id: str | None = None, *, limit: int = 100,
                        offset: int = 0) -> tuple[ip.ProgrammeEnrolment, ...]:
        if donor_id is not None:
            self._store.get_donor(donor_id.strip())
            donor_id = donor_id.strip()
        return self._page("iron_program_enrolments", {"donor_id": donor_id},
                          "enrolled_on, enrolment_id", ip.ProgrammeEnrolment,
                          limit=limit, offset=offset)

    def dispense(self, dispensing: ip.Dispensing, *, actor: str,
                 today: date | None = None) -> ip.Dispensing:
        """Hand over one pack; totals never pass the scheduled course.

        Cumulative dispensing cannot exceed the scheduled tablets,
        and reported doses taken cannot exceed tablets ever dispensed
        — both are recording errors, refused rather than absorbed
        into an adherence figure nobody could explain.
        """
        with self._write(actor) as recorder:
            enrolment = self.get_enrolment(dispensing.enrolment_id)
            stored = ip.validate_dispensing(replace(dispensing, actor=recorder), enrolment,
                                            today=today or utc_now().date())
            self._require_new("iron_program_dispensing", stored.dispense_id,
                              "duplicate_iron_program_dispensing")
            prior = self.dispensings(enrolment.enrolment_id)
            dispensed_total = sum(item.tablets_dispensed for item in prior)
            taken_total = sum(item.tablets_taken for item in prior)
            if dispensed_total + stored.tablets_dispensed > enrolment.scheduled_tablets:
                block(f"dispensing {stored.tablets_dispensed} tablets passes the "
                      f"{enrolment.scheduled_tablets} scheduled for {enrolment.enrolment_id} "
                      f"({dispensed_total} already dispensed)", "iron_program_over_dispense")
            if taken_total + stored.tablets_taken > dispensed_total + stored.tablets_dispensed:
                block(f"reported {taken_total + stored.tablets_taken} doses taken passes "
                      f"{dispensed_total + stored.tablets_dispensed} tablets dispensed for "
                      f"{enrolment.enrolment_id}", "iron_program_taken_exceeds_dispensed")
            self._insert("iron_program_dispensing", stored)
            self._audit_event(recorder, "iron_program.dispense", stored.dispense_id,
                              f"{enrolment.enrolment_id} {enrolment.donor_id} dispensed "
                              f"{stored.tablets_dispensed} tablets on "
                              f"{stored.dispensed_on.isoformat()}, "
                              f"{stored.tablets_taken} taken since last visit")
        return stored

    def dispensings(self, enrolment_id: str) -> tuple[ip.Dispensing, ...]:
        self.get_enrolment(enrolment_id)
        return self._query_records(
            ip.Dispensing,
            "SELECT * FROM iron_program_dispensing WHERE enrolment_id = ?"
            " ORDER BY dispensed_on, dispense_id", (enrolment_id.strip(),))

    def _deferral_window(self, donor_id: str, start: date, stop: date,
                         *, inclusive_stop: bool) -> ip.DeferralWindow:
        """Assessments in a window; ineligible ones are the deferrals."""
        operator = "<=" if inclusive_stop else "<"
        row = self._query_one(
            "SELECT COUNT(*) AS presentations,"
            " COALESCE(SUM(CASE WHEN eligible = 0 THEN 1 ELSE 0 END), 0) AS deferrals"
            f" FROM donor_assessments WHERE donor_id = ? AND assessed_on >= ?"
            f" AND assessed_on {operator} ?",
            (donor_id, start.isoformat(), stop.isoformat()))
        if row is None:  # COUNT always returns a row; keep the type honest
            return ip.DeferralWindow(0, 0)
        return ip.DeferralWindow(int(row["presentations"]), int(row["deferrals"]))

    def _effectiveness(self, enrolment: ip.ProgrammeEnrolment,
                       on: date) -> ip.ProgrammeEffectiveness:
        """Year before enrolment against enrolment to ``on``."""
        baseline = self._deferral_window(
            enrolment.donor_id, enrolment.enrolled_on - timedelta(days=365),
            enrolment.enrolled_on, inclusive_stop=False)
        followup = self._deferral_window(enrolment.donor_id, enrolment.enrolled_on, on,
                                         inclusive_stop=True)
        return ip.effectiveness(baseline, followup)

    def summary(self, enrolment_id: str, *, on: date | None = None) -> EnrolmentSummary:
        """Adherence, response, effectiveness, and cost for one course."""
        enrolment = self.get_enrolment(enrolment_id)
        donor = self._store.get_donor(enrolment.donor_id)
        as_of = on or utc_now().date()
        packs = self.dispensings(enrolment.enrolment_id)
        adherence = ip.adherence(enrolment, packs, on=as_of)
        schedule = ip.dispensing_schedule(enrolment)
        next_slot = next((slot for slot in schedule
                          if slot.cumulative_tablets > adherence.tablets_dispensed), None)
        followups = self._query_records(
            FerritinResult,
            "SELECT * FROM ferritin_results WHERE donor_id = ?"
            " AND assayed_on > ? AND assayed_on <= ?"
            " ORDER BY assayed_on DESC, result_id DESC LIMIT 1",
            (enrolment.donor_id, enrolment.enrolled_on.isoformat(), as_of.isoformat()))
        response = None
        if followups:
            response = ip.evaluate_response(
                enrolment.baseline_ferritin_ng_ml, followups[0].ferritin_ng_ml, donor.sex,
                baseline_on=enrolment.enrolled_on, followup_on=followups[0].assayed_on)
        return EnrolmentSummary(
            enrolment, as_of, adherence, schedule, next_slot,
            followups[0].result_id if followups else None, response,
            enrolment.cost_minor(adherence.tablets_dispensed),
            self._effectiveness(enrolment, as_of))

    def programme_summary(self, *, on: date | None = None) -> ProgrammeSummary:
        """Every course pooled: adherence, response, cost, deferrals."""
        as_of = on or utc_now().date()
        summaries = tuple(self.summary(enrolment.enrolment_id, on=as_of)
                          for enrolment in self.list_enrolments(limit=1000))
        total_cost = sum(item.cost_incurred_minor for item in summaries)
        evaluated = [item for item in summaries if item.response is not None]
        responders = sum(1 for item in evaluated
                         if item.response is not None and item.response.response.is_response)
        baseline = ip.DeferralWindow(
            sum(item.effectiveness.baseline.presentations for item in summaries),
            sum(item.effectiveness.baseline.deferrals for item in summaries))
        followup = ip.DeferralWindow(
            sum(item.effectiveness.followup.presentations for item in summaries),
            sum(item.effectiveness.followup.deferrals for item in summaries))
        pooled = ip.effectiveness(baseline, followup)
        return ProgrammeSummary(
            as_of, summaries, total_cost,
            ip.cost_per_donor(total_cost, len(summaries)), len(evaluated), responders,
            ip.cost_per_outcome(total_cost, responders), pooled,
            ip.cost_per_outcome(total_cost, pooled.deferrals_avoided or Fraction(0)))


@dataclass(frozen=True)
class EnrolmentSummary:
    """One course as of a date, derived from stored rows on read."""

    enrolment: ip.ProgrammeEnrolment
    as_of: date
    adherence: ip.Adherence
    schedule: tuple[ip.DispenseSlot, ...]
    next_dispense: ip.DispenseSlot | None
    followup_result_id: str | None
    response: ip.ResponseEvaluation | None
    cost_incurred_minor: int
    effectiveness: ip.ProgrammeEffectiveness

    @property
    def non_adherent(self) -> bool:
        return self.adherence.state is ip.AdherenceState.NON_ADHERENT


@dataclass(frozen=True)
class ProgrammeSummary:
    """The whole programme pooled, exact rates and minor-unit costs."""

    as_of: date
    summaries: tuple[EnrolmentSummary, ...]
    total_cost_minor: int
    cost_per_donor_minor: Fraction | None
    evaluated_count: int
    responder_count: int
    cost_per_responder_minor: Fraction | None
    effectiveness: ip.ProgrammeEffectiveness
    cost_per_deferral_avoided_minor: Fraction | None

    @property
    def enrolment_count(self) -> int:
        return len(self.summaries)

    @property
    def non_adherent_ids(self) -> tuple[str, ...]:
        return tuple(item.enrolment.enrolment_id for item in self.summaries
                     if item.non_adherent)
