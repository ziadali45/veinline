"""Persistence for transfusion reaction workups and their summary.

Reporting derives grade and imputability from the evidence and vital
signs in the same transaction that stores the reaction, its pre/post
vitals, any already-completed checklist tests, and the audit rows, so
the stored verdict can never disagree with the inputs it came from.
The patient is an opaque reference (never a name); the unit must
exist, and a cited transfusion record must link that patient to that
unit. Workup items only append: a completed test is never un-done.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from veinline.failures import block, missing, reject
from veinline.reactions import (
    AlternativeCause,
    GradeAssessment,
    ImputabilityAssessment,
    LungDiscrimination,
    ReportingDeadlines,
    SeverityGrade,
    TransfusionReaction,
    TransfusionReactionType,
    VitalDelta,
    VitalSigns,
    WorkupAssessment,
    WorkupItem,
    analyse_vitals,
    assess_imputability,
    assess_workup,
    discriminate_trali_taco,
    grade_reaction,
    normalise_tests,
    reporting_deadlines,
    required_workup,
    validate_transfusion_reaction,
)
from veinline.records import from_row
from veinline.reporting_store import require_period
from veinline.repository import Repository
from veinline.timeutil import require_aware, utc_now


@dataclass(frozen=True)
class ReactionReport:
    """Everything a reporter supplies; verdicts are derived, not given."""

    reaction_id: str
    patient_ref: str
    unit_id: str
    reaction_type: TransfusionReactionType
    onset_at: datetime
    reported_at: datetime
    onset_minutes: int
    symptoms: str
    pre_vitals: VitalSigns
    post_vitals: VitalSigns
    evidence: tuple[str, ...] = ()
    alternative_cause: AlternativeCause = AlternativeCause.NONE
    transfusion_id: str | None = None
    completed_tests: tuple[str, ...] = ()
    notes: str = ""


class ReactionsStore(Repository):
    """Transfusion reaction workups against one database."""

    def report(self, report: ReactionReport, *, actor: str) -> TransfusionReaction:
        """Store one reaction with derived grade/imputability and audit."""
        delta = analyse_vitals(report.pre_vitals, report.post_vitals)
        grade = grade_reaction(report.evidence, delta).grade
        imputability = assess_imputability(
            report.reaction_type, onset_minutes=report.onset_minutes,
            evidence=report.evidence, alternative=report.alternative_cause,
            delta=delta).level
        with self._write(actor, report.reported_at) as recorder:
            self._require_linkage(report)
            self._require_new("transfusion_reactions", report.reaction_id.strip(),
                              "duplicate_reaction")
            reaction = validate_transfusion_reaction(TransfusionReaction(
                report.reaction_id, report.patient_ref, report.unit_id,
                report.reaction_type, report.onset_at, report.reported_at,
                report.onset_minutes, grade, imputability, report.alternative_cause,
                report.symptoms, report.evidence, report.transfusion_id,
                report.notes, recorder), now=utc_now())
            self._insert("transfusion_reactions", reaction)
            for phase, vitals in (("pre", report.pre_vitals),
                                  ("post", report.post_vitals)):
                self._insert("reaction_vitals", vitals,
                             reaction_id=reaction.reaction_id, phase=phase)
            for test_code in normalise_tests(report.completed_tests):
                self._insert("reaction_workup_items", WorkupItem(
                    reaction.reaction_id, test_code, report.reported_at))
            detail = (f"{reaction.unit_id} {reaction.reaction_type.value}"
                      f" {reaction.grade.value} {reaction.imputability.value}")
            self._audit_event(recorder, "reaction_workup.report",
                              reaction.reaction_id, detail)
            self._audit(recorder, "reaction_workup.reported", "component_unit",
                        reaction.unit_id, detail)
        return reaction

    def _require_linkage(self, report: ReactionReport) -> None:
        """The unit must exist; a cited transfusion must link patient+unit."""
        if not self._exists("SELECT 1 FROM component_units WHERE unit_id = ?",
                            (report.unit_id.strip(),)):
            missing(f"unit {report.unit_id} not found", "unit_not_found")
        if report.transfusion_id is None:
            return
        row = self._query_one(
            "SELECT unit_id, recipient_ref FROM transfusions WHERE transfusion_id = ?",
            (report.transfusion_id.strip(),))
        if row is None:
            missing(f"transfusion {report.transfusion_id} not found",
                    "transfusion_not_found")
        if row["unit_id"] != report.unit_id.strip() or \
                row["recipient_ref"] != report.patient_ref.strip():
            block(f"transfusion {report.transfusion_id} does not link patient"
                  f" {report.patient_ref} to unit {report.unit_id}",
                  "transfusion_link_mismatch")

    def get_reaction(self, reaction_id: str) -> TransfusionReaction:
        return self._get("transfusion_reactions", reaction_id.strip(),
                         "reaction_not_found", TransfusionReaction)

    def vitals(self, reaction_id: str) -> tuple[VitalSigns, VitalSigns]:
        """Pre/post observation sets for one reaction, in that order."""
        self.get_reaction(reaction_id)
        rows = self._query(
            "SELECT * FROM reaction_vitals WHERE reaction_id = ?"
            " ORDER BY CASE phase WHEN 'pre' THEN 0 ELSE 1 END",
            (reaction_id.strip(),))
        pre, post = (from_row(VitalSigns, row) for row in rows)
        return pre, post

    def list_reactions(self, *, patient_ref: str | None = None,
                       unit_id: str | None = None,
                       reaction_type: TransfusionReactionType | None = None,
                       limit: int = 100,
                       offset: int = 0) -> tuple[TransfusionReaction, ...]:
        filters: dict[str, object] = {"patient_ref": patient_ref, "unit_id": unit_id,
                                      "reaction_type": reaction_type}
        return self._page("transfusion_reactions", filters, "onset_at, reaction_id",
                          TransfusionReaction, limit=limit, offset=offset)

    def workup_items(self, reaction_id: str) -> tuple[WorkupItem, ...]:
        self.get_reaction(reaction_id)
        rows = self._query(
            "SELECT * FROM reaction_workup_items WHERE reaction_id = ?"
            " ORDER BY completed_at, test_code", (reaction_id.strip(),))
        return tuple(from_row(WorkupItem, row) for row in rows)

    def complete_test(self, reaction_id: str, test_code: str, *, result: str = "",
                      completed_at: datetime, actor: str) -> WorkupItem:
        """Append one completed checklist test; duplicates are refused."""
        (code,) = normalise_tests((test_code,))
        require_aware(completed_at, message="completed_at must carry a timezone")
        with self._write(actor, completed_at) as recorder:
            reaction = self.get_reaction(reaction_id)
            if completed_at < reaction.onset_at:
                reject("completed_at cannot be before onset_at", "completed_before_onset")
            if self._exists("SELECT 1 FROM reaction_workup_items"
                            " WHERE reaction_id = ? AND test_code = ?",
                            (reaction.reaction_id, code)):
                block(f"{code} already completed for {reaction.reaction_id}",
                      "duplicate_workup_item")
            item = WorkupItem(reaction.reaction_id, code, completed_at, result.strip())
            self._insert("reaction_workup_items", item)
            self._audit_event(recorder, "reaction_workup.test", reaction.reaction_id,
                              f"{code} {item.result}".strip())
        return item

    def workup(self, reaction_id: str) -> WorkupView:
        """Full workup view; TRALI/TACO discrimination for lung types."""
        reaction = self.get_reaction(reaction_id)
        pre, post = self.vitals(reaction_id)
        delta = analyse_vitals(pre, post)
        items = self.workup_items(reaction_id)
        lung = reaction.reaction_type in (TransfusionReactionType.TRALI,
                                          TransfusionReactionType.TACO)
        return WorkupView(
            reaction, delta, grade_reaction(reaction.evidence, delta),
            assess_imputability(reaction.reaction_type,
                                onset_minutes=reaction.onset_minutes,
                                evidence=reaction.evidence,
                                alternative=reaction.alternative_cause, delta=delta),
            assess_workup(reaction.reaction_type,
                          tuple(item.test_code for item in items)),
            discriminate_trali_taco(onset_minutes=reaction.onset_minutes,
                                    evidence=reaction.evidence, delta=delta)
            if lung else None,
            reporting_deadlines(reaction.grade, reaction.onset_at), items)

    def summary(self, date_from: date, date_to: date, *,
                units_transfused: int | None = None) -> ReactionSummary:
        """Exact rates per 1000 units by type and grade for a period.

        The denominator is the period's transfusion records unless the
        caller states units transfused (a hospital return may cover
        units this service did not record transfusing).
        """
        start, end = require_period(date_from, date_to)
        if units_transfused is not None and units_transfused < 0:
            reject("units_transfused cannot be negative", "negative_units_transfused")
        units = units_transfused if units_transfused is not None else self._count(
            "SELECT COUNT(*) FROM transfusions"
            " WHERE substr(transfused_at, 1, 10) BETWEEN ? AND ?", (start, end))
        rows = self._query(
            "SELECT reaction_id, reaction_type, grade FROM transfusion_reactions"
            " WHERE substr(onset_at, 1, 10) BETWEEN ? AND ?"
            " ORDER BY onset_at, reaction_id", (start, end))
        by_type = self._rates(rows, "reaction_type",
                              [kind.value for kind in TransfusionReactionType], units)
        by_grade = self._rates(rows, "grade",
                               [grade.value for grade in SeverityGrade], units)
        severe = sum(1 for row in rows
                     if SeverityGrade.parse(str(row["grade"])).is_severe)
        return ReactionSummary(date_from, date_to, units, len(rows),
                               _rate(len(rows), units), by_type, by_grade, severe,
                               self._incomplete_count(rows))

    @staticmethod
    def _rates(rows: list[sqlite3.Row], column: str, keys: list[str],
               units: int) -> tuple[ReactionRate, ...]:
        counts = dict.fromkeys(keys, 0)
        for row in rows:
            counts[str(row[column])] += 1
        return tuple(ReactionRate(key, counts[key], _rate(counts[key], units))
                     for key in keys)

    def _incomplete_count(self, rows: list[sqlite3.Row]) -> int:
        incomplete = 0
        for row in rows:
            done = {str(item["test_code"]) for item in self._query(
                "SELECT test_code FROM reaction_workup_items WHERE reaction_id = ?",
                (row["reaction_id"],))}
            required = required_workup(
                TransfusionReactionType.parse(str(row["reaction_type"])))
            if any(test not in done for test in required):
                incomplete += 1
        return incomplete



@dataclass(frozen=True)
class WorkupView:
    """One reaction's full workup: verdicts, checklist, deadlines."""

    reaction: TransfusionReaction
    delta: VitalDelta
    grade: GradeAssessment
    imputability: ImputabilityAssessment
    workup: WorkupAssessment
    discrimination: LungDiscrimination | None
    deadlines: ReportingDeadlines
    items: tuple[WorkupItem, ...]


@dataclass(frozen=True)
class ReactionRate:
    key: str
    count: int
    rate_per_1000: Fraction | None


@dataclass(frozen=True)
class ReactionSummary:
    date_from: date
    date_to: date
    units_transfused: int
    total: int
    overall_rate_per_1000: Fraction | None
    by_type: tuple[ReactionRate, ...]
    by_grade: tuple[ReactionRate, ...]
    severe_count: int
    incomplete_count: int


def _rate(count: int, units: int) -> Fraction | None:
    """Exact reactions per 1000 units; no denominator, no rate."""
    return Fraction(count * 1000, units) if units else None

