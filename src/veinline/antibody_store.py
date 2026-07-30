"""Persistence for antibody investigations and historical antibodies.

The panel analysis is always recomputed live from the stored cells, so
a cell added late changes the verdict without rewriting history. A
conclusion is signed off once per case and, for every clinically
significant specificity it names, writes the permanent historical
record in the same transaction: evanescence means a later negative
screen must never be able to make that requirement disappear, so the
history lives in its own table keyed by patient, not on the case.
Every write audits in its transaction and requires an actor.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

from veinline import antibody as ab
from veinline.failures import block
from veinline.repository import Repository
from veinline.validation import require_identifier, validate_page


class AntibodyStore(Repository):
    """Investigation cases, panel cells, conclusions and history."""

    def open_case(self, case: ab.InvestigationCase, *, at: datetime,
                  actor: str) -> ab.InvestigationCase:
        with self._write(actor, at) as recorder:
            checked = ab.validate_case(replace(case, actor=recorder))
            if checked.status is not ab.CaseStatus.OPEN:
                block("a new investigation case opens in open status",
                      "antibody_case_not_open")
            self._require_new("antibody_cases", checked.case_id,
                              "duplicate_antibody_case")
            self._insert("antibody_cases", checked)
            self._audit_event(
                recorder, "antibody.case", checked.case_id,
                f"{checked.patient_ref} sample {checked.sample_id} "
                f"screen {checked.screen_result.value}")
        return checked

    def get_case(self, case_id: str) -> ab.InvestigationCase:
        return self._get("antibody_cases", case_id.strip(),
                         "antibody_case_not_found", ab.InvestigationCase)

    def list_cases(self, *, patient_ref: str | None = None,
                   status: ab.CaseStatus | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[ab.InvestigationCase, ...]:
        validate_page(limit, offset)
        return self._page(
            "antibody_cases",
            {"patient_ref": patient_ref.strip() if patient_ref else None,
             "status": status},
            "opened_on, case_id", ab.InvestigationCase,
            limit=limit, offset=offset)

    def cells(self, case_id: str) -> tuple[ab.PanelCell, ...]:
        self.get_case(case_id)
        return self._query_records(
            ab.PanelCell,
            "SELECT * FROM antibody_panel_cells WHERE case_id = ?"
            " ORDER BY cell_id", (case_id.strip(),))

    def analysis(self, case_id: str) -> ab.PanelAnalysis:
        """The live rule-out and identification verdict for a case."""
        return ab.analyse_panel(self.cells(case_id))

    def _move(self, case: ab.InvestigationCase, target: ab.CaseStatus,
              *, on: date, recorder: str, detail: str) -> ab.InvestigationCase:
        moved = ab.move_case(case, target, on=on)
        self._update("antibody_cases", moved.case_id,
                     {"status": moved.status.value,
                      "closed_on": (moved.closed_on.isoformat()
                                    if moved.closed_on else None)})
        self._audit_event(recorder, "antibody.status", moved.case_id, detail)
        return moved

    def add_cell(self, cell: ab.PanelCell, *, at: datetime,
                 actor: str) -> ab.PanelCell:
        """Record one panel cell; the first moves the case to working."""
        with self._write(actor, at) as recorder:
            case = self.get_case(cell.case_id)
            if not case.status.accepts_cells:
                block(f"case {case.case_id} is {case.status.value} and "
                      "accepts no more panel cells",
                      "antibody_case_not_accepting_cells")
            checked = ab.validate_cell(replace(cell, actor=recorder))
            if self._exists(
                    "SELECT 1 FROM antibody_panel_cells"
                    " WHERE case_id = ? AND cell_id = ?",
                    (checked.case_id, checked.cell_id)):
                block(f"panel cell {checked.cell_id} already recorded "
                      f"for case {checked.case_id}", "duplicate_panel_cell")
            self._insert("antibody_panel_cells", checked)
            self._audit_event(
                recorder, "antibody.cell", checked.case_id,
                f"cell {checked.cell_id} grade {checked.grade} "
                f"enzyme {checked.enzyme_grade}")
            if case.status is ab.CaseStatus.OPEN:
                self._move(case, ab.CaseStatus.INVESTIGATING,
                           on=at.date(), recorder=recorder,
                           detail="panel recording started")
        return checked

    def mark_inconclusive(self, case_id: str, *, at: datetime,
                          actor: str) -> ab.InvestigationCase:
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            return self._move(case, ab.CaseStatus.INCONCLUSIVE,
                              on=at.date(), recorder=recorder,
                              detail="panel inconclusive")

    def resume(self, case_id: str, *, at: datetime,
               actor: str) -> ab.InvestigationCase:
        """Return an inconclusive case to the bench for more cells."""
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            return self._move(case, ab.CaseStatus.INVESTIGATING,
                              on=at.date(), recorder=recorder,
                              detail="investigation resumed")

    def close_case(self, case_id: str, *, at: datetime,
                   actor: str) -> ab.InvestigationCase:
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            return self._move(case, ab.CaseStatus.CLOSED, on=at.date(),
                              recorder=recorder, detail="case closed")

    def cancel_case(self, case_id: str, *, at: datetime,
                    actor: str) -> ab.InvestigationCase:
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            return self._move(case, ab.CaseStatus.CANCELLED, on=at.date(),
                              recorder=recorder, detail="case cancelled")

    def conclusion(self, case_id: str) -> ab.Conclusion | None:
        """The signed-off conclusion for a case, if one exists."""
        self.get_case(case_id)
        rows = self._query_records(
            ab.Conclusion,
            "SELECT * FROM antibody_conclusions WHERE case_id = ?",
            (case_id.strip(),))
        return rows[0] if rows else None

    def conclude(self, case_id: str, specificities: tuple[str, ...], *,
                 at: datetime, actor: str, notes: str = "") -> ab.Conclusion:
        """Sign off a case and write its permanent history rows.

        A specificity the recorded panel rules out cannot be concluded:
        that is a transcription error or a misread panel, and either
        way it must be resolved at the bench, not signed over. Every
        clinically significant specificity concluded joins the
        patient's historical record in the same transaction, keeping
        the earliest identification date if it was already known.
        """
        with self._write(actor, at) as recorder:
            case = self.get_case(case_id)
            if self.conclusion(case_id) is not None:
                block(f"case {case.case_id} already has a conclusion",
                      "duplicate_antibody_conclusion")
            judged = ab.build_conclusion(case, specificities, on=at.date(),
                                         actor=recorder, notes=notes)
            analysis = self.analysis(case_id)
            contradicted = [name for name in judged.specificities
                            if name in analysis.ruled_out]
            if contradicted:
                block(f"panel rules out {contradicted}; resolve before "
                      "concluding", "antibody_specificity_ruled_out")
            self._insert("antibody_conclusions", judged)
            for antigen in judged.antigen_negative_required:
                self._record_history_locked(
                    patient_ref=case.patient_ref, specificity=antigen,
                    on=judged.concluded_on, source_case_id=case.case_id,
                    recorder=recorder)
            self._move(case, ab.CaseStatus.CONCLUDED, on=at.date(),
                       recorder=recorder,
                       detail="concluded "
                       + (", ".join(ab.specificity_name(name)
                                    for name in judged.specificities)
                          or "no antibody identified"))
        return judged

    def _record_history_locked(self, *, patient_ref: str, specificity: str,
                               on: date, source_case_id: str,
                               recorder: str) -> ab.HistoricalAntibody | None:
        """Insert a history row unless the patient already carries it."""
        existing = self._query_records(
            ab.HistoricalAntibody,
            "SELECT * FROM antibody_history"
            " WHERE patient_ref = ? AND specificity = ?",
            (patient_ref, specificity))
        if existing:
            return None
        record = ab.validate_history(ab.HistoricalAntibody(
            history_id=self._next_derived_id(
                "antibody_history", "patient_ref", patient_ref, "HIST"),
            patient_ref=patient_ref, specificity=specificity,
            first_identified_on=on, source_case_id=source_case_id,
            clinically_significant=ab.is_clinically_significant(specificity),
            actor=recorder))
        self._insert("antibody_history", record)
        self._audit_event(
            recorder, "antibody.history", record.history_id,
            f"{patient_ref} {ab.specificity_name(specificity)} "
            f"first identified {on.isoformat()}")
        return record

    def record_history(self, record: ab.HistoricalAntibody, *,
                       at: datetime, actor: str) -> ab.HistoricalAntibody:
        """Record a specificity identified elsewhere, permanently.

        Significance is derived from the specificity, never asserted:
        a historical anti-K cannot be filed as insignificant.
        """
        with self._write(actor, at) as recorder:
            checked = ab.validate_history(replace(
                record, actor=recorder,
                clinically_significant=ab.is_clinically_significant(
                    record.specificity)))
            self._require_new("antibody_history", checked.history_id,
                              "duplicate_historical_antibody")
            if self._exists(
                    "SELECT 1 FROM antibody_history"
                    " WHERE patient_ref = ? AND specificity = ?",
                    (checked.patient_ref, checked.specificity)):
                block(f"{checked.patient_ref} already carries "
                      f"{ab.specificity_name(checked.specificity)}",
                      "duplicate_historical_antibody")
            self._insert("antibody_history", checked)
            self._audit_event(
                recorder, "antibody.history", checked.history_id,
                f"{checked.patient_ref} "
                f"{ab.specificity_name(checked.specificity)} "
                f"first identified {checked.first_identified_on.isoformat()}")
        return checked

    def history(self, patient_ref: str) -> tuple[ab.HistoricalAntibody, ...]:
        """Every historical specificity for a patient, panel order.

        This is the evanescence query: it answers from the permanent
        record alone, whatever the latest screen showed.
        """
        cleaned = require_identifier(patient_ref, "patient_ref")
        rows = self._query_records(
            ab.HistoricalAntibody,
            "SELECT * FROM antibody_history WHERE patient_ref = ?",
            (cleaned,))
        order = {name: index for index, name in enumerate(ab.ANTIGEN_ORDER)}
        return tuple(sorted(rows, key=lambda row: order[row.specificity]))

    def antigen_negative_requirements(
            self, patient_ref: str) -> tuple[str, ...]:
        """Antigens units for this patient must be negative for, for good."""
        return tuple(record.specificity for record in self.history(patient_ref)
                     if record.clinically_significant)
