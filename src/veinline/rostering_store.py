"""Persistence for workforce rosters and their assignments.

Planning records the whole bundle and its audit row in one
transaction, infeasible or not. Check and summary re-derive the
verdict from stored rows plus the live competency ledger, so a
reassessment or lapse is reflected, never masked by a cached flag.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.competency import StaffMember, StandingStatus, standing_for
from veinline.competency_store import CompetencyStore
from veinline.repository import Repository
from veinline.rostering import (
    Roster,
    RosterAssignment,
    RosterBundle,
    RosterEvaluation,
    RosterShift,
    ShiftRequirement,
    StaffAvailability,
    evaluate_roster,
    validate_bundle,
)
from veinline.timeutil import utc_now


@dataclass(frozen=True)
class RosterAssessment:
    bundle: RosterBundle
    evaluation: RosterEvaluation


class RosteringStore(Repository):
    """Rosters over a shared store; one transaction per plan."""

    def plan_roster(
        self, bundle: RosterBundle, *, actor: str, at: datetime | None = None,
    ) -> RosterAssessment:
        """Record a roster whole; the verdict may still be infeasible.

        Referenced staff and competencies must exist (not-found,
        exit 1) because a roster naming nobody real cannot be judged;
        everything judgeable records, violations included.
        """
        checked = validate_bundle(bundle)
        moment = at or utc_now()
        roster = replace(checked.roster, actor=actor.strip(), created_at=moment)
        checked = replace(checked, roster=roster)
        with self._write(actor, at=moment) as planner:
            self._require_new("rosters", roster.roster_id, "duplicate_roster")
            staff = self._resolve_staff(checked)
            self._resolve_competencies(checked)
            evaluation = evaluate_roster(checked, staff, self._standings(checked, staff))
            self._insert("rosters", roster)
            for table, rows in (("roster_shifts", checked.shifts),
                                ("roster_requirements", checked.requirements),
                                ("roster_availability", checked.availability),
                                ("roster_assignments", checked.assignments)):
                for row in rows:
                    self._insert(table, row)
            verdict = "feasible" if evaluation.feasible else (
                f"infeasible, {len(evaluation.violations)} violations: "
                + ", ".join(item.code for item in evaluation.violations))
            self._audit(planner, "rostering.plan", "roster", roster.roster_id,
                        f"{roster.name} {roster.starts_on.isoformat()}"
                        f"..{roster.ends_on.isoformat()}: {len(checked.shifts)} shifts,"
                        f" coverage {evaluation.coverage}, {verdict}")
        return RosterAssessment(checked, evaluation)

    def _resolve_staff(self, bundle: RosterBundle) -> dict[str, StaffMember]:
        competency = CompetencyStore(self._store)
        ids = sorted({item.staff_id for item in bundle.availability}
                     | {item.staff_id for item in bundle.assignments})
        return {staff_id: competency.get_staff(staff_id) for staff_id in ids}

    def _resolve_competencies(self, bundle: RosterBundle) -> None:
        competency = CompetencyStore(self._store)
        ids = sorted({item.competency_id for item in bundle.requirements}
                     | {item.competency_id for item in bundle.assignments})
        for competency_id in ids:
            competency.get_definition(competency_id)

    def _standings(
        self, bundle: RosterBundle, staff: dict[str, StaffMember],
    ) -> dict[tuple[str, str, str], StandingStatus]:
        """Competency status per assignment on its shift's start date."""
        competency = CompetencyStore(self._store)
        definitions = {item.competency_id: item
                       for item in competency.list_definitions(limit=1000)}
        trainings = competency.list_training()
        assessments = competency.list_assessments()
        shifts = {shift.shift_id: shift for shift in bundle.shifts}
        standings: dict[tuple[str, str, str], StandingStatus] = {}
        for item in bundle.assignments:
            key = (item.staff_id, item.competency_id, item.shift_id)
            if key in standings or item.staff_id not in staff:
                continue
            standings[key] = standing_for(
                staff[item.staff_id], definitions[item.competency_id],
                trainings, assessments,
                shifts[item.shift_id].starts_at.date()).status
        return standings

    def get_roster(self, roster_id: str) -> Roster:
        return self._get("rosters", roster_id.strip(), "roster_not_found", Roster)

    def list_rosters(
        self, *, limit: int = 100, offset: int = 0,
    ) -> tuple[Roster, ...]:
        return self._page("rosters", {}, "starts_on, roster_id", Roster,
                          limit=limit, offset=offset)

    def load_bundle(self, roster_id: str) -> RosterBundle:
        roster = self.get_roster(roster_id)
        scope: dict[str, object] = {"roster_id": roster.roster_id}
        return RosterBundle(
            roster,
            self._page("roster_shifts", scope, "starts_at, shift_id",
                       RosterShift, limit=1000),
            self._page("roster_requirements", scope, "shift_id, competency_id",
                       ShiftRequirement, limit=1000),
            self._page("roster_availability", scope, "staff_id, starts_at",
                       StaffAvailability, limit=1000),
            self._page("roster_assignments", scope, "assignment_id",
                       RosterAssignment, limit=1000))

    def check_roster(self, roster_id: str) -> RosterAssessment:
        """Re-judge one stored roster against today's ledger."""
        bundle = self.load_bundle(roster_id)
        staff = self._resolve_staff(bundle)
        return RosterAssessment(
            bundle, evaluate_roster(bundle, staff, self._standings(bundle, staff)))

    def summary(
        self, roster_id: str | None = None,
    ) -> tuple[RosterAssessment, ...]:
        """One roster's assessment, or every roster's in period order."""
        if roster_id is not None:
            return (self.check_roster(roster_id),)
        return tuple(self.check_roster(roster.roster_id)
                     for roster in self.list_rosters(limit=1000))
