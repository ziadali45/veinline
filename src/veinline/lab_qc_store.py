"""Persistence for QC lots and runs, and the per-test QC status.

Runs are append-only and evaluated from the lot's full history each
time they are read, so the verdict stored nowhere can never disagree
with the Westgard rules in ``veinline.lab_qc``. The audit row for a
run does record the verdict and rules as they stood when it landed.

Status semantics: for each level of a test, the current lot is the
most recently added one. Adding a replacement lot therefore retires
the old lot's verdict from the status (its history stays readable),
which is also the recovery path when a rejected lot has expired and
can no longer be run. A test with no lots reports ``no_qc`` and a
current lot with no runs reports ``no_runs``; neither blocks release
— only a latest verdict of reject does, per the release guard in
``veinline.testing_store``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from veinline.failures import block, missing, reject
from veinline.lab_qc import (
    LeveyJenningsSummary,
    QcEvaluation,
    QcLevel,
    QcLot,
    QcRun,
    QcVerdict,
    decimal_text,
    evaluate_z_series,
    summarise_values,
    validate_qc_lot,
    validate_qc_run,
    z_score,
)
from veinline.repository import Repository
from veinline.testing import TestCode
from veinline.timeutil import stored_datetime
from veinline.validation import validate_page


@dataclass(frozen=True)
class QcRunOutcome:
    lot: QcLot
    run: QcRun
    evaluation: QcEvaluation


@dataclass(frozen=True)
class QcChartPoint:
    run: QcRun
    z: Fraction
    evaluation: QcEvaluation


@dataclass(frozen=True)
class QcChart:
    lot: QcLot
    summary: LeveyJenningsSummary
    points: tuple[QcChartPoint, ...]


@dataclass(frozen=True)
class QcLevelStatus:
    test_code: TestCode
    level: QcLevel
    lot: QcLot | None
    latest_run: QcRun | None
    evaluation: QcEvaluation | None
    expired: bool

    @property
    def state(self) -> str:
        if self.lot is None:
            return "no_qc"
        if self.evaluation is None:
            return "no_runs"
        return self.evaluation.verdict.value


@dataclass(frozen=True)
class QcTestStatus:
    test_code: TestCode
    levels: tuple[QcLevelStatus, ...]

    @property
    def overall(self) -> str:
        """Worst level state: reject, then warning, then the rest."""
        states = {level.state for level in self.levels}
        for worst in ("reject", "warning", "accept", "no_runs"):
            if worst in states:
                return worst
        return "no_qc"

    @property
    def blocking(self) -> tuple[QcLevelStatus, ...]:
        """Levels whose latest verdict rejects: release must wait."""
        return tuple(level for level in self.levels if level.state == "reject")


def _lot_from_row(row: sqlite3.Row) -> QcLot:
    return QcLot(lot_id=str(row["lot_id"]), test_code=TestCode.parse(str(row["test_code"])),
                 level=QcLevel.parse(str(row["level"])), lot_number=str(row["lot_number"]),
                 target_mean=Decimal(str(row["target_mean"])),
                 target_sd=Decimal(str(row["target_sd"])), unit=str(row["unit"]),
                 expiry_date=date.fromisoformat(str(row["expiry_date"])),
                 notes=str(row["notes"]))


def _run_from_row(row: sqlite3.Row) -> QcRun:
    return QcRun(run_id=str(row["run_id"]), lot_id=str(row["lot_id"]),
                 value=Decimal(str(row["value"])),
                 performed_at=stored_datetime(str(row["performed_at"])),
                 performed_by=str(row["performed_by"]), notes=str(row["notes"]))


class LabQcStore(Repository):
    """QC lots, runs, status, and chart data over a shared Store."""

    def add_lot(self, lot: QcLot, *, actor: str, at: datetime) -> QcLot:
        """Book QC material in; an expired lot is refused at the door."""
        checked = validate_qc_lot(lot)
        if checked.is_expired_on(at.date()):
            reject(f"QC lot {checked.lot_id} expired on {checked.expiry_date}",
                   "qc_lot_expired_on_receipt")
        with self._write(actor, at) as receiver:
            self._require_new("qc_lots", checked.lot_id, "duplicate_qc_lot")
            if self._exists(
                    "SELECT 1 FROM qc_lots WHERE test_code = ? AND level = ? AND lot_number = ?",
                    (checked.test_code.value, checked.level.value, checked.lot_number)):
                block(f"lot number {checked.lot_number} already held for "
                      f"{checked.test_code.value} {checked.level.value}",
                      "duplicate_qc_lot_number")
            self._insert("qc_lots", checked, target_mean=decimal_text(checked.target_mean),
                         target_sd=decimal_text(checked.target_sd))
            detail = (f"{checked.test_code.value} {checked.level.value} "
                      f"mean {decimal_text(checked.target_mean)} "
                      f"sd {decimal_text(checked.target_sd)} {checked.unit}")
            self._audit(receiver, "qc.lot_added", "qc_lot", checked.lot_id, detail)
        return self.get_lot(checked.lot_id)

    def get_lot(self, lot_id: str) -> QcLot:
        row = self._query_one("SELECT * FROM qc_lots WHERE lot_id = ?", (lot_id.strip(),))
        if row is None:
            missing(f"QC lot {lot_id} is not recorded", "qc_lot_not_found")
        return _lot_from_row(row)

    def list_lots(self, *, test_code: TestCode | None = None, level: QcLevel | None = None,
                  limit: int = 100, offset: int = 0) -> tuple[QcLot, ...]:
        validate_page(limit, offset)
        rows = self._query(
            "SELECT * FROM qc_lots WHERE (? IS NULL OR test_code = ?)"
            " AND (? IS NULL OR level = ?) ORDER BY test_code, level, expiry_date, lot_id"
            " LIMIT ? OFFSET ?",
            (test_code.value if test_code else None, test_code.value if test_code else None,
             level.value if level else None, level.value if level else None, limit, offset))
        return tuple(_lot_from_row(row) for row in rows)

    def _runs(self, lot_id: str) -> tuple[QcRun, ...]:
        rows = self._query("SELECT * FROM qc_runs WHERE lot_id = ? ORDER BY rowid", (lot_id,))
        return tuple(_run_from_row(row) for row in rows)

    def runs_for(self, lot_id: str, *, limit: int = 100, offset: int = 0) -> tuple[QcRun, ...]:
        lot = self.get_lot(lot_id)
        validate_page(limit, offset)
        return self._runs(lot.lot_id)[offset:offset + limit]

    def _points(self, lot: QcLot) -> tuple[QcChartPoint, ...]:
        points: list[QcChartPoint] = []
        zs: list[Fraction] = []
        for run in self._runs(lot.lot_id):
            zs.append(z_score(lot, run.value))
            points.append(QcChartPoint(run, zs[-1], evaluate_z_series(zs)))
        return tuple(points)

    def record_run(self, lot_id: str, value: Decimal, *, actor: str, at: datetime,
                   notes: str = "") -> QcRunOutcome:
        """Record one QC measurement and score it against the history.

        A warning or rejection is still recorded — the run happened,
        and hiding it would falsify the series the next run is judged
        against. The caller reads the verdict from the outcome.
        """
        with self._write(actor, at) as recorder:
            lot = self.get_lot(lot_id)
            if lot.is_expired_on(at.date()):
                block(f"QC lot {lot.lot_id} expired on {lot.expiry_date}; "
                      "expired material cannot be run", "qc_lot_expired")
            history = self._runs(lot.lot_id)
            if history and at < history[-1].performed_at:
                reject(f"QC runs for {lot.lot_id} must be recorded in performed order",
                       "qc_run_out_of_order")
            run = validate_qc_run(QcRun(
                run_id=self._next_derived_id("qc_runs", "lot_id", lot.lot_id, "QCR"),
                lot_id=lot.lot_id, value=value, performed_at=at,
                performed_by=recorder, notes=notes))
            self._insert("qc_runs", run, value=decimal_text(run.value))
            evaluation = self._points(lot)[-1].evaluation
            rules = ",".join(evaluation.rules) or "-"
            detail = (f"{lot.test_code.value} {lot.level.value} value "
                      f"{decimal_text(run.value)} z {evaluation.z} "
                      f"{evaluation.verdict.value} rules {rules}")
            self._audit(recorder, "qc.run_recorded", "qc_lot", lot.lot_id, detail)
            return QcRunOutcome(lot, run, evaluation)

    def chart(self, lot_id: str, *, last: int | None = None) -> QcChart:
        """Levey-Jennings points and summary, optionally the last N runs.

        Rule verdicts on the shown points are still evaluated over
        the full history up to each point; only the summary window
        and the displayed points narrow to ``last``.
        """
        lot = self.get_lot(lot_id)
        if last is not None and last < 1:
            reject("last must be at least 1", "bad_last")
        points = self._points(lot)
        shown = points if last is None else points[-last:]
        summary = summarise_values(lot, [point.run.value for point in shown])
        return QcChart(lot, summary, shown)

    def _current_lot(self, test_code: TestCode, level: QcLevel) -> QcLot | None:
        row = self._query_one(
            "SELECT * FROM qc_lots WHERE test_code = ? AND level = ? ORDER BY rowid DESC",
            (test_code.value, level.value))
        return None if row is None else _lot_from_row(row)

    def status_for_test(self, test_code: TestCode, *, on: date) -> QcTestStatus:
        levels: list[QcLevelStatus] = []
        for level in QcLevel:
            lot = self._current_lot(test_code, level)
            if lot is None:
                levels.append(QcLevelStatus(test_code, level, None, None, None, False))
                continue
            points = self._points(lot)
            latest = points[-1] if points else None
            levels.append(QcLevelStatus(
                test_code, level, lot, latest.run if latest else None,
                latest.evaluation if latest else None, lot.is_expired_on(on)))
        return QcTestStatus(test_code, tuple(levels))

    def blocking_levels(self, test_codes: Iterable[TestCode], *,
                        on: date) -> tuple[QcLevelStatus, ...]:
        """Rejected current levels across ``test_codes``: the release guard."""
        blocked: list[QcLevelStatus] = []
        for code in test_codes:
            blocked.extend(self.status_for_test(code, on=on).blocking)
        return tuple(blocked)

    def verdict_for(self, lot_id: str) -> QcVerdict | None:
        """Latest verdict for one lot, or None before its first run."""
        points = self._points(self.get_lot(lot_id))
        return points[-1].evaluation.verdict if points else None
