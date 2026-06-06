"""Persistence for remote blood fridge stock snapshots and issues.

An issue and the fridge stock snapshot it was judged against are
written together, audited, in one transaction: the snapshot freezes
par counts, temperatures, monitoring, and wastage, and the issue
freezes the electronic-crossmatch facts. Par standing, excursion
quarantine, allocation, eligibility, replenishment, and wastage are
derived live by ``veinline.remote_issue.assess_remote_issue``, never
stored, so a stored row cannot disagree with the rules judging it.
A fridge's current standing is its latest snapshot; history is never
edited, only superseded by the next issue's snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import missing, reject
from veinline.records import from_row
from veinline.remote_issue import (
    FridgeStock,
    ParStatus,
    RemoteIssue,
    RemoteIssueAssessment,
    ReplenishmentUrgency,
    assess_remote_issue,
    validate_issue,
    validate_stock,
)
from veinline.repository import Repository
from veinline.validation import validate_page

_JOIN = ("SELECT * FROM remote_issues"
         " JOIN remote_fridge_stock USING (stock_id)")


class RemoteIssueStore(Repository):
    """Remote fridge stock and issues over a shared store."""

    def record_issue(self, stock: FridgeStock, issue: RemoteIssue, *,
                     at: datetime, actor: str) -> RemoteIssueAssessment:
        """Record one issue with its stock snapshot, audited."""
        with self._write(actor, at) as recorder:
            checked_stock = validate_stock(
                replace(stock, recorded_at=at, recorded_by=recorder))
            checked_issue = validate_issue(
                replace(issue, issued_at=at, actor=recorder))
            if checked_issue.stock_id != checked_stock.stock_id:
                reject("issue stock_id does not match the stock snapshot",
                       "remote_stock_mismatch")
            self._require_new("remote_fridge_stock", checked_stock.stock_id,
                              "duplicate_remote_stock")
            self._require_new("remote_issues", checked_issue.issue_id,
                              "duplicate_remote_issue")
            result = assess_remote_issue(checked_stock, checked_issue)
            self._insert("remote_fridge_stock", checked_stock)
            self._insert("remote_issues", checked_issue)
            detail = (f"{checked_stock.fridge_id} {checked_issue.patient_ref}"
                      f" {checked_issue.patient_group.value}"
                      f" requested {checked_issue.units_requested}"
                      f" allocated {result.allocation.allocated}"
                      f" eligible {result.eligible}"
                      f" reasons {','.join(result.reason_codes) or '-'}"
                      f" par {result.par.status.value} fill {result.par.fill_rate}"
                      f" excursion {result.temperature.excursion}"
                      f" quarantine {result.temperature.quarantine}"
                      f" replenish {result.replenishment.total_order_units}"
                      f" {result.replenishment.urgency.value}"
                      f" wastage {result.wastage.wastage_rate}")
            self._audit_event(recorder, "remote_issue.issue",
                              checked_issue.issue_id, detail)
        return result

    def _assessments(self, sql: str,
                     params: tuple[object, ...] = ()) -> tuple[RemoteIssueAssessment, ...]:
        return tuple(assess_remote_issue(from_row(FridgeStock, row),
                                         from_row(RemoteIssue, row))
                     for row in self._query(sql, params))

    def get_issue(self, issue_id: str) -> RemoteIssueAssessment:
        rows = self._assessments(f"{_JOIN} WHERE issue_id = ?", (issue_id.strip(),))
        if rows == ():
            missing(f"remote issue {issue_id.strip()} not found", "remote_issue_not_found")
        return rows[0]

    def latest_for_fridge(self, fridge_id: str) -> RemoteIssueAssessment:
        """A fridge's current standing: its newest stock snapshot."""
        rows = self._assessments(
            f"{_JOIN} WHERE fridge_id = ?"
            " ORDER BY recorded_at DESC, stock_id DESC LIMIT 1", (fridge_id.strip(),))
        if not rows:
            missing(f"fridge {fridge_id.strip()} has no stock snapshot", "fridge_not_found")
        return rows[0]

    def latest_per_fridge(self, *, limit: int = 100,
                          offset: int = 0) -> tuple[RemoteIssueAssessment, ...]:
        validate_page(limit, offset)
        rows = self._assessments(
            f"{_JOIN} ORDER BY recorded_at DESC, stock_id DESC")
        newest: dict[str, RemoteIssueAssessment] = {}
        for result in rows:
            newest.setdefault(result.stock.fridge_id, result)
        ordered = [newest[fridge_id] for fridge_id in sorted(newest)]
        return tuple(ordered[offset:offset + limit])

    def list_issues(self, *, fridge_id: str | None = None,
                    patient_ref: str | None = None, limit: int = 100,
                    offset: int = 0) -> tuple[RemoteIssueAssessment, ...]:
        """Recorded issues oldest first, optionally scoped."""
        limit, offset = validate_page(limit, offset)
        clauses, params = [], []
        for column, value in (("fridge_id", fridge_id), ("patient_ref", patient_ref)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value.strip())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return self._assessments(
            f"{_JOIN}{where} ORDER BY issued_at, issue_id LIMIT ? OFFSET ?",
            (*params, limit, offset))

    def summary(self, *, limit: int = 100, offset: int = 0) -> RemoteSummary:
        """Aggregate latest fridge standings with all-issue counts.

        Stock, replenishment, and wastage totals judge each fridge's
        latest snapshot only -- summing snapshots would double-count
        receipts -- while issue counts cover every recorded issue.
        Paging bounds the fridge list the totals are taken over.
        """
        fridges = self.latest_per_fridge(limit=limit, offset=offset)
        issues = self._assessments(f"{_JOIN} ORDER BY issued_at, issue_id")
        on_hand = sum(item.par.total_on_hand for item in fridges)
        par = sum(item.par.total_par for item in fridges)
        received = sum(item.stock.units_received for item in fridges)
        wasted = sum(item.wastage.wasted for item in fridges)
        eligible = [item for item in issues if item.eligible]
        return RemoteSummary(
            fridges=fridges,
            below_par_fridges=tuple(item.stock.fridge_id for item in fridges
                                    if item.par.below_par),
            critical_fridges=tuple(item.stock.fridge_id for item in fridges
                                   if item.par.status is ParStatus.CRITICAL),
            excursion_fridges=tuple(item.stock.fridge_id for item in fridges
                                    if item.temperature.excursion),
            quarantine_fridges=tuple(item.stock.fridge_id for item in fridges
                                     if item.temperature.quarantine),
            urgent_fridges=tuple(
                item.stock.fridge_id for item in fridges
                if item.replenishment.urgency is ReplenishmentUrgency.URGENT),
            total_on_hand=on_hand, total_par=par,
            fill_rate=Fraction(on_hand, par) if par else None,
            total_replenishment_units=sum(
                item.replenishment.total_order_units for item in fridges),
            units_received=received, units_wasted=wasted,
            wastage_rate=Fraction(wasted, received) if received else None,
            issues_total=len(issues), eligible_issues=len(eligible),
            ineligible_issues=len(issues) - len(eligible),
            units_requested=sum(item.issue.units_requested for item in issues),
            units_allocated=sum(item.allocation.allocated for item in eligible))


@dataclass(frozen=True)
class RemoteSummary:
    fridges: tuple[RemoteIssueAssessment, ...]
    below_par_fridges: tuple[str, ...]
    critical_fridges: tuple[str, ...]
    excursion_fridges: tuple[str, ...]
    quarantine_fridges: tuple[str, ...]
    urgent_fridges: tuple[str, ...]
    total_on_hand: int
    total_par: int
    fill_rate: Fraction | None
    total_replenishment_units: int
    units_received: int
    units_wasted: int
    wastage_rate: Fraction | None
    issues_total: int
    eligible_issues: int
    ineligible_issues: int
    units_requested: int
    units_allocated: int

    @property
    def alert(self) -> bool:
        return bool(self.below_par_fridges or self.excursion_fridges
                    or self.quarantine_fridges)
