"""Persistence for screening-algorithm evaluations, pools, summary.

An evaluation records the panel outcomes exactly as judged for one
donation, with the derived state/disposition per marker and the
release decision, in one audited transaction. Recording an evaluation
never moves the donation itself: release/discard of units stays with
the testing area, this area is the algorithm's ledger and analytics.
Pools likewise record member donations and individual resolution
outcomes so held/discarded members are traceable per donation.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from veinline import screening_algo as algo
from veinline.donation_rows import donation_snapshot
from veinline.repository import Repository, insert
from veinline.screening_algo import Marker, MarkerResult, Outcome, ReleaseDecision
from veinline.validation import require_identifier


@dataclass(frozen=True)
class EvaluationRecord:
    evaluation_id: str
    donation_id: str
    evaluated_at: datetime
    decision: ReleaseDecision
    actor: str
    notes: str = ""


@dataclass(frozen=True)
class RecordedEvaluation:
    record: EvaluationRecord
    results: tuple[MarkerResult, ...]
    panel: algo.PanelAssessment


class ScreeningAlgoStore(Repository):
    """Screening evaluations and NAT pools against one database."""

    def evaluate(self, evaluation_id: str, donation_id: str,
                 results: tuple[MarkerResult, ...], *, evaluated_at: datetime,
                 notes: str = "", actor: str) -> RecordedEvaluation:
        """Judge and record one donation's panel, audited atomically."""
        require_identifier(evaluation_id, "evaluation_id")
        panel = algo.evaluate_panel(results)
        ordered = tuple(sorted(results, key=lambda r: algo.PANEL.index(r.marker)))
        with self._write(actor, evaluated_at) as recorder:
            donation_snapshot(self._store, donation_id)
            self._require_new("screening_algo_evaluations", evaluation_id,
                              "duplicate_screening_evaluation")
            record = EvaluationRecord(evaluation_id, donation_id, evaluated_at,
                                      panel.decision, recorder, notes.strip())
            self._insert("screening_algo_evaluations", record)
            for result, judged in zip(ordered, panel.assessments, strict=True):
                insert(self._store, "screening_algo_marker_results", {
                    "evaluation_id": evaluation_id, "marker": result.marker.value,
                    "initial": result.initial.value,
                    "repeats": ",".join(r.value for r in result.repeats),
                    "confirmatory": (result.confirmatory.value
                                     if result.confirmatory else None),
                    "state": judged.state.value,
                    "disposition": judged.disposition.value})
            detail = (f"{donation_id} decision {panel.decision.value}"
                      f" markers {len(ordered)}/{len(algo.PANEL)}")
            if panel.reasons:
                detail += f" reasons {';'.join(panel.reasons)}"
            self._audit_event(recorder, "screening_algo.evaluated",
                              evaluation_id, detail)
        return RecordedEvaluation(record, ordered, panel)

    def get_evaluation(self, evaluation_id: str) -> RecordedEvaluation:
        """One recorded evaluation, results rebuilt in panel order."""
        record = self._get("screening_algo_evaluations", evaluation_id,
                           "screening_evaluation_not_found", EvaluationRecord)
        rows = self._query(
            "SELECT * FROM screening_algo_marker_results WHERE evaluation_id = ?",
            (evaluation_id,))
        results = tuple(sorted((self._result(row) for row in rows),
                               key=lambda r: algo.PANEL.index(r.marker)))
        return RecordedEvaluation(record, results, algo.evaluate_panel(results))

    @staticmethod
    def _result(row: sqlite3.Row) -> MarkerResult:
        repeats, confirmatory = str(row["repeats"]), row["confirmatory"]
        return MarkerResult(
            Marker.parse(str(row["marker"])), Outcome.parse(str(row["initial"])),
            tuple(Outcome.parse(part) for part in repeats.split(",") if part),
            algo.ConfirmatoryOutcome.parse(str(confirmatory)) if confirmatory else None)

    def list_evaluations(self, *, donation_id: str | None = None,
                         decision: ReleaseDecision | None = None,
                         limit: int = 100,
                         offset: int = 0) -> tuple[EvaluationRecord, ...]:
        filters: dict[str, object] = {"donation_id": donation_id, "decision": decision}
        return self._page("screening_algo_evaluations", filters,
                          "evaluated_at, evaluation_id", EvaluationRecord,
                          limit=limit, offset=offset)
