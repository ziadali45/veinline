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
from veinline.records import Noted
from veinline.repository import Repository, insert, sum_by
from veinline.screening_algo import Marker, MarkerResult, Outcome, ReleaseDecision
from veinline.validation import require_identifier


@dataclass(frozen=True)
class EvaluationRecord(Noted):
    evaluation_id: str
    donation_id: str
    evaluated_at: datetime
    decision: ReleaseDecision
    actor: str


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
                                      panel.decision, recorder, notes=notes.strip())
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

    def record_pool(self, pool_id: str, marker: Marker, members: tuple[str, ...],
                    outcome: Outcome, individual: dict[str, Outcome] | None = None,
                    *, recorded_at: datetime, notes: str = "",
                    actor: str) -> RecordedPool:
        """Record one NAT minipool and its resolution, audited."""
        require_identifier(pool_id, "pool_id")
        resolution = algo.resolve_pool(marker, members, outcome, individual)
        steps = algo.deconvolution_steps(marker, members)
        with self._write(actor, recorded_at) as recorder:
            for member in resolution.members:
                donation_snapshot(self._store, member.donation_id)
            self._require_new("screening_algo_pools", pool_id,
                              "duplicate_screening_pool")
            record = PoolRecord(pool_id, marker, outcome, recorded_at,
                                recorder, notes=notes.strip())
            self._insert("screening_algo_pools", record)
            for position, member in enumerate(resolution.members, start=1):
                retest = (individual or {}).get(member.donation_id)
                insert(self._store, "screening_algo_pool_members", {
                    "pool_id": pool_id, "donation_id": member.donation_id,
                    "position": position,
                    "individual_outcome": retest.value if retest else None,
                    "disposition": member.disposition.value})
            held = ",".join(resolution.donations(algo.Disposition.HELD)) or "-"
            discarded = ",".join(resolution.donations(algo.Disposition.DISCARD)) or "-"
            detail = (f"{marker.value} pool {outcome.value}"
                      f" members {len(resolution.members)} held {held}"
                      f" discard {discarded}")
            self._audit_event(recorder, "screening_algo.pool_recorded",
                              pool_id, detail)
        return RecordedPool(record, resolution, steps)

    def get_pool(self, pool_id: str) -> RecordedPool:
        """One recorded pool with its member resolution rebuilt."""
        record = self._get("screening_algo_pools", pool_id,
                           "screening_pool_not_found", PoolRecord)
        rows = self._query(
            "SELECT * FROM screening_algo_pool_members WHERE pool_id = ?"
            " ORDER BY position", (pool_id,))
        members = tuple(str(row["donation_id"]) for row in rows)
        individual = {str(row["donation_id"]): Outcome.parse(
            str(row["individual_outcome"]))
            for row in rows if row["individual_outcome"] is not None}
        resolution = algo.resolve_pool(record.marker, members, record.outcome,
                                       individual)
        steps = algo.deconvolution_steps(record.marker, members)
        return RecordedPool(record, resolution, steps)

    def summary(self) -> ScreeningSummary:
        """Yield per marker and overall, decisions, pool outcomes.

        Overall yield resolves over marker results (eight per full
        panel); the evaluation and decision counts beside it keep the
        per-donation picture from being read into those fractions.
        """
        rows = self._query("SELECT * FROM screening_algo_marker_results")
        by_marker: dict[Marker, list[MarkerResult]] = {m: [] for m in algo.PANEL}
        for row in rows:
            result = self._result(row)
            by_marker[result.marker].append(result)
        markers = tuple(MarkerYield(marker, algo.analyse_yield(
            algo.counts_from_results(tuple(by_marker[marker]))))
            for marker in algo.PANEL)
        totals = algo.YieldCounts(
            tested=sum(m.analysis.counts.tested for m in markers),
            initially_reactive=sum(m.analysis.counts.initially_reactive
                                   for m in markers),
            repeat_reactive=sum(m.analysis.counts.repeat_reactive for m in markers),
            confirmed_positive=sum(m.analysis.counts.confirmed_positive
                                   for m in markers),
            confirmed_negative=sum(m.analysis.counts.confirmed_negative
                                   for m in markers))
        decisions = sum_by(self._query(
            "SELECT decision, COUNT(*) AS n FROM screening_algo_evaluations"
            " GROUP BY decision"), "decision")
        outcomes = sum_by(self._query(
            "SELECT outcome, COUNT(*) AS n FROM screening_algo_pools"
            " GROUP BY outcome"), "outcome")
        members = sum_by(self._query(
            "SELECT disposition, COUNT(*) AS n FROM screening_algo_pool_members"
            " GROUP BY disposition"), "disposition")
        return ScreeningSummary(sum(decisions.values()), decisions, markers,
                                algo.analyse_yield(totals), sum(outcomes.values()),
                                outcomes, members)


@dataclass(frozen=True)
class PoolRecord(Noted):
    pool_id: str
    marker: Marker
    outcome: Outcome
    recorded_at: datetime
    actor: str


@dataclass(frozen=True)
class RecordedPool:
    record: PoolRecord
    resolution: algo.PoolResolution
    steps: tuple[algo.PoolStep, ...]


@dataclass(frozen=True)
class MarkerYield:
    marker: Marker
    analysis: algo.YieldAnalysis


@dataclass(frozen=True)
class ScreeningSummary:
    evaluations: int
    decisions: dict[str, int]
    markers: tuple[MarkerYield, ...]
    overall: algo.YieldAnalysis
    pools: int
    pool_outcomes: dict[str, int]
    pool_members: dict[str, int]
