"""Persistence for post-donation reports, actions, and letters.

Intake verifies the donation belongs to the reporting donor and was
collected on the date the report claims, so a mistyped identifier
cannot quarantine another donor's components. Component states are
read in one joined query (units, transfusions, issues) -- never one
query per unit. Actioning a case stores every disposition, moves
in-stock units to quarantine (releasing any reservation), and
records hospital recall notices and recipient-lookback referrals
by hospital only: no recipient reference is stored in this area.
Audit detail carries the category and counts, never the donor's
reported details.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime

from veinline import post_donation as pd
from veinline.failures import missing, reject
from veinline.repository import Repository
from veinline.validation import validate_page

_IN_STOCK = {"available", "reserved", "quarantined", "return_quarantine"}
_TERMINAL = {"expired": pd.ComponentState.EXPIRED,
             "discarded": pd.ComponentState.DISCARDED,
             "pooled": pd.ComponentState.DISCARDED,
             "split": pd.ComponentState.DISCARDED}



class PostDonationStore(Repository):
    """Post-donation cases over a shared store."""

    def report(self, report: pd.PdiReport, *, at: datetime,
               actor: str) -> pd.PdiReport:
        """Record one donor-initiated report in ``received`` state."""
        with self._write(actor, at) as recorder:
            checked = pd.validate_report(replace(report, actor=recorder))
            if checked.status is not pd.CaseStatus.RECEIVED:
                reject("a new report starts received", "pdi_report_not_received")
            self._require_new("pdi_reports", checked.report_id,
                              "duplicate_pdi_report")
            self._store.get_donor(checked.donor_id)
            self._check_donation(checked)
            self._insert("pdi_reports", checked)
            self._audit_event(
                recorder, "post_donation.reported", checked.report_id,
                f"donor {checked.donor_id} donation {checked.donation_id} "
                f"{checked.category.value} via {checked.channel.value} "
                f"within_window {checked.within_window}")
        return checked

    def _check_donation(self, report: pd.PdiReport) -> None:
        row = self._query_one(
            "SELECT donor_id, substr(collected_at, 1, 10) AS collected_on"
            " FROM donations WHERE donation_id = ?", (report.donation_id,))
        if row is None:
            missing(f"donation {report.donation_id} not found", "donation_not_found")
        if str(row["donor_id"]) != report.donor_id:
            reject("donation belongs to a different donor",
                   "pdi_donation_donor_mismatch")
        if str(row["collected_on"]) != report.donated_on.isoformat():
            reject("donated_on does not match the donation record",
                   "pdi_donation_date_mismatch")

    def get(self, report_id: str) -> pd.PdiReport:
        return self._get("pdi_reports", report_id.strip(),
                         "pdi_report_not_found", pd.PdiReport)

    def list_reports(self, *, status: pd.CaseStatus | None = None,
                     donor_id: str | None = None,
                     category: pd.PdiCategory | None = None,
                     limit: int = 100,
                     offset: int = 0) -> tuple[pd.PdiReport, ...]:
        validate_page(limit, offset)
        return self._page(
            "pdi_reports",
            {"status": status, "donor_id": donor_id, "category": category},
            "reported_at, report_id", pd.PdiReport, limit=limit, offset=offset)

    def _component_rows(
            self, donation_ids: tuple[str, ...]
    ) -> dict[str, list[tuple[pd.AffectedComponent, str]]]:
        """Component states for many donations in one joined query."""
        grouped: dict[str, list[tuple[pd.AffectedComponent, str]]] = {
            donation_id: [] for donation_id in donation_ids}
        if not donation_ids:
            return grouped
        marks = ", ".join("?" for _ in donation_ids)
        rows = self._query(
            "SELECT u.donation_id, u.unit_id, u.status,"
            " t.hospital_id AS transfusion_hospital,"
            " i.hospital_id AS issue_hospital"
            " FROM component_units u"
            " LEFT JOIN transfusions t ON t.unit_id = u.unit_id"
            " LEFT JOIN issue_units iu ON iu.unit_id = u.unit_id"
            " LEFT JOIN issues i ON i.issue_id = iu.issue_id"
            f" WHERE u.donation_id IN ({marks})"
            " ORDER BY u.donation_id, u.unit_id", donation_ids)
        for row in rows:
            grouped[str(row["donation_id"])].append(
                (self._affected(row), str(row["status"])))
        return grouped

    @staticmethod
    def _affected(row: sqlite3.Row) -> pd.AffectedComponent:
        status = str(row["status"])
        transfused_hospital = row["transfusion_hospital"]
        issued_hospital = row["issue_hospital"]
        if transfused_hospital is not None:
            return pd.AffectedComponent(str(row["unit_id"]),
                                        pd.ComponentState.TRANSFUSED,
                                        str(transfused_hospital))
        if status == "issued":
            return pd.AffectedComponent(
                str(row["unit_id"]), pd.ComponentState.ISSUED,
                "" if issued_hospital is None else str(issued_hospital))
        if status in _IN_STOCK:
            return pd.AffectedComponent(str(row["unit_id"]),
                                        pd.ComponentState.IN_STOCK)
        return pd.AffectedComponent(str(row["unit_id"]), _TERMINAL[status])

    def components(self, donation_id: str) -> tuple[pd.AffectedComponent, ...]:
        """Every component from the donation with its current state."""
        rows = self._component_rows((donation_id.strip(),))[donation_id.strip()]
        return tuple(item for item, _ in rows)

    def assess(self, report_id: str) -> pd.PdiAssessment:
        """Judge the stored report against live component states."""
        report = self.get(report_id)
        return pd.assess(report, self.components(report.donation_id))

