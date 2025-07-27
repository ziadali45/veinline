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

from dataclasses import dataclass
from datetime import datetime

from veinline.failures import block, missing
from veinline.reactions import (
    AlternativeCause,
    TransfusionReaction,
    TransfusionReactionType,
    VitalSigns,
    WorkupItem,
    analyse_vitals,
    assess_imputability,
    grade_reaction,
    normalise_tests,
    validate_transfusion_reaction,
)
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now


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

