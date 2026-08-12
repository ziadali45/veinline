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
from dataclasses import dataclass, replace
from datetime import datetime

from veinline import post_donation as pd
from veinline.failures import block, missing, reject
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import validate_page

_IN_STOCK = {"available", "reserved", "quarantined", "return_quarantine"}
_TERMINAL = {"expired": pd.ComponentState.EXPIRED,
             "discarded": pd.ComponentState.DISCARDED,
             "pooled": pd.ComponentState.DISCARDED,
             "split": pd.ComponentState.DISCARDED}



@dataclass(frozen=True)
class CaseStanding:
    """One case whole: report, judgement, SLA, actions, letters."""

    report: pd.PdiReport
    assessment: pd.PdiAssessment
    sla: pd.SlaVerdict
    actions: tuple[pd.ComponentAction, ...]
    notifications: tuple[pd.DonorNotification, ...]


@dataclass(frozen=True)
class PdiSummary:
    """Queue counts and breaches as of one moment."""

    total: int
    received: int
    triaged: int
    actioned: int
    closed: int
    triggered_open: int
    sla_breached: int
    quarantined: int
    hospital_notices: int
    lookback_referrals: int
    notifications_sent: int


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
    def _advance(self, report_id: str, to: pd.CaseStatus, *, at: datetime,
                 actor: str) -> pd.PdiReport:
        with self._write(actor, at) as recorder:
            current = self.get(report_id)
            moved = pd.transition(current, to, at=at)
            field = {pd.CaseStatus.TRIAGED: "triaged_at",
                     pd.CaseStatus.ACTIONED: "actioned_at",
                     pd.CaseStatus.CLOSED: "closed_at"}[to]
            stamp = getattr(moved, field)
            changed = self._update_guarded(
                "pdi_reports", moved.report_id,
                {"status": to.value, field: format_datetime(stamp)},
                ("status", current.status.value))
            if changed != 1:
                block(f"case {moved.report_id} changed during {to.value}",
                      "pdi_case_changed")
            self._audit_event(recorder, f"post_donation.{to.value}",
                              moved.report_id, f"donor {moved.donor_id}")
        return moved

    def triage(self, report_id: str, *, at: datetime, actor: str) -> pd.PdiReport:
        return self._advance(report_id, pd.CaseStatus.TRIAGED, at=at, actor=actor)

    def close(self, report_id: str, *, at: datetime, actor: str) -> pd.PdiReport:
        return self._advance(report_id, pd.CaseStatus.CLOSED, at=at, actor=actor)

    def action(self, report_id: str, *, at: datetime,
               actor: str) -> pd.PdiAssessment:
        """Action a triaged case: store dispositions, quarantine stock.

        In-stock units move to quarantine in the same transaction,
        releasing any reservation they held; issued and transfused
        units are recorded as a hospital recall notice and a
        recipient-lookback referral for the areas that own them.
        """
        with self._write(actor, at) as recorder:
            report = self.get(report_id)
            rows = self._component_rows((report.donation_id,))[report.donation_id]
            judged = pd.assess(report, tuple(item for item, _ in rows))
            moved = pd.transition(report, pd.CaseStatus.ACTIONED, at=at)
            raw_status = {item.unit_id: raw for item, raw in rows}
            for decided in judged.dispositions:
                self._insert("pdi_component_actions", pd.ComponentAction(
                    action_id=f"PDIA-{report.report_id}-{decided.unit_id}",
                    report_id=report.report_id, unit_id=decided.unit_id,
                    component_state=decided.state,
                    disposition=decided.disposition, reason=decided.reason,
                    hospital_id=decided.hospital_id, actor=recorder))
                if decided.disposition is pd.Disposition.QUARANTINE:
                    self._quarantine(decided.unit_id,
                                     raw_status[decided.unit_id], at, recorder)
            self._update("pdi_reports", report.report_id,
                         {"status": moved.status.value,
                          "actioned_at": format_datetime(at)})
            self._audit_event(
                recorder, "post_donation.actioned", report.report_id,
                f"triggered {judged.triggered} "
                f"quarantine {judged.count(pd.Disposition.QUARANTINE)} "
                f"hospital_notices "
                f"{judged.count(pd.Disposition.HOSPITAL_RECALL_NOTICE)} "
                f"lookback_referrals "
                f"{judged.count(pd.Disposition.RECIPIENT_LOOKBACK_REFERRAL)} "
                f"no_action {judged.count(pd.Disposition.NO_ACTION)}")
        return judged

    def _quarantine(self, unit_id: str, raw_status: str, at: datetime,
                    actor: str) -> None:
        if raw_status == "reserved":
            self._release_reservation(unit_id, at, actor)
        if raw_status in ("available", "reserved"):
            moved = self._update_guarded(
                "component_units", unit_id, {"status": "quarantined"},
                ("status", raw_status))
            if moved != 1:
                block(f"unit {unit_id} changed during quarantine",
                      "pdi_unit_changed")
            self._audit(actor, "unit.quarantine", "component_unit", unit_id,
                        "post-donation information quarantine")

    def _release_reservation(self, unit_id: str, at: datetime, actor: str) -> None:
        row = self._query_one(
            "SELECT allocation_id FROM allocations"
            " WHERE unit_id = ? AND status = 'reserved'", (unit_id,))
        if row is None:
            return
        allocation_id = str(row["allocation_id"])
        self._update("allocations", allocation_id, {
            "status": "released", "released_at": format_datetime(at),
            "release_reason": "post-donation information quarantine"})
        self._audit_event(actor, "allocation.released", allocation_id,
                          f"unit={unit_id} post-donation quarantine")

    def actions(self, report_id: str) -> tuple[pd.ComponentAction, ...]:
        self.get(report_id)
        return self._query_records(
            pd.ComponentAction,
            "SELECT * FROM pdi_component_actions WHERE report_id = ?"
            " ORDER BY unit_id", (report_id.strip(),))
    def notify(self, notification: pd.DonorNotification, *, at: datetime,
               actor: str) -> pd.DonorNotification:
        """Record dispatch of the donor letter for an actioned case."""
        with self._write(actor, at) as recorder:
            report = self.get(notification.report_id)
            if report.status not in (pd.CaseStatus.ACTIONED, pd.CaseStatus.CLOSED):
                reject("donor letter follows actioning the case",
                       "pdi_notify_before_action")
            judged = self.assess(report.report_id)
            checked = pd.validate_notification(
                replace(notification, actor=recorder), report, judged)
            self._require_new("pdi_notifications", checked.notification_id,
                              "duplicate_pdi_notification")
            self._insert("pdi_notifications", checked)
            self._audit_event(
                recorder, "post_donation.notified", checked.report_id,
                f"donor {checked.donor_id} {checked.template.value} "
                f"via {checked.channel.value} "
                f"on {checked.dispatched_on.isoformat()}")
        return checked

    def notifications(self, report_id: str) -> tuple[pd.DonorNotification, ...]:
        self.get(report_id)
        return self._query_records(
            pd.DonorNotification,
            "SELECT * FROM pdi_notifications WHERE report_id = ?"
            " ORDER BY dispatched_on, notification_id", (report_id.strip(),))

    def standing(self, report_id: str, *, as_of: datetime) -> CaseStanding:
        report = self.get(report_id)
        judged = self.assess(report_id)
        return CaseStanding(
            report=report, assessment=judged,
            sla=pd.sla_verdict(report, judged, as_of=as_of),
            actions=self.actions(report_id),
            notifications=self.notifications(report_id))

    def _open_judged(self) -> list[tuple[pd.PdiReport, pd.PdiAssessment]]:
        """Open cases with assessments, in two queries however many."""
        reports = self._query_records(
            pd.PdiReport,
            "SELECT * FROM pdi_reports WHERE status != 'closed'"
            " ORDER BY reported_at, report_id")
        grouped = self._component_rows(
            tuple({report.donation_id for report in reports}))
        return [(report, pd.assess(
            report, tuple(item for item, _ in grouped[report.donation_id])))
            for report in reports]

    def summary(self, *, as_of: datetime) -> PdiSummary:
        """Queue standing; breaches judged live over open cases."""
        counts = {str(row["status"]): int(row["n"]) for row in self._query(
            "SELECT status, COUNT(*) AS n FROM pdi_reports GROUP BY status")}
        dispositions = {
            str(row["disposition"]): int(row["n"]) for row in self._query(
                "SELECT disposition, COUNT(*) AS n"
                " FROM pdi_component_actions GROUP BY disposition")}
        open_cases = self._open_judged()
        return PdiSummary(
            total=sum(counts.values()), received=counts.get("received", 0),
            triaged=counts.get("triaged", 0), actioned=counts.get("actioned", 0),
            closed=counts.get("closed", 0),
            triggered_open=sum(judged.triggered for _, judged in open_cases),
            sla_breached=sum(
                pd.sla_verdict(report, judged, as_of=as_of).breached
                for report, judged in open_cases),
            quarantined=dispositions.get("quarantine", 0),
            hospital_notices=dispositions.get("hospital_recall_notice", 0),
            lookback_referrals=dispositions.get(
                "recipient_lookback_referral", 0),
            notifications_sent=self._count(
                "SELECT COUNT(*) FROM pdi_notifications"))

    def overdue(self, *, as_of: datetime) -> tuple[pd.PdiReport, ...]:
        """Open cases breaching an SLA deadline as of ``as_of``."""
        return tuple(
            report for report, judged in self._open_judged()
            if pd.sla_verdict(report, judged, as_of=as_of).breached)
