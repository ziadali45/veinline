"""Persistence for clinical audit cycles.

Every mutation is one transaction with its audit row, actor required.
Lifecycle guards are checked against stored state here: cases only
land while a cycle is planned/collecting, analysis needs sampled
cases, a below-target cycle needs an action plan before it closes,
and an action plan linked to CAPA must agree with that CAPA's
nonconformance. Sample candidates are drawn from the transfusion or
crossmatch records the cycle says it samples, in record order, so a
sample is reproducible rather than cherry-picked.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline.audit_cycles import (
    AuditActionPlan,
    AuditCase,
    AuditCycle,
    AuditFinding,
    AuditTopic,
    AuditTopicKind,
    CycleComparison,
    CycleCompliance,
    CycleStatus,
    SampleSource,
    compare_cycles,
    compliance,
    validate_action_plan,
    validate_case,
    validate_cycle,
    validate_topic,
)
from veinline.failures import block, reject
from veinline.quality_store import QualityStore
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import format_datetime
from veinline.validation import validate_page


@dataclass(frozen=True)
class SampleCandidate:
    """One record a cycle could sample next, in deterministic order."""

    source_record_id: str
    case_ref: str
    occurred_on: date


class AuditCycleStore(Repository):
    """Audit topics, cycles, sampled cases, findings, action plans."""

    def add_topic(self, topic: AuditTopic, *, actor: str) -> AuditTopic:
        checked = validate_topic(topic)
        with self._write(actor) as creator:
            self._require_new("audit_topics", checked.topic_id, "duplicate_audit_topic")
            self._insert("audit_topics", checked)
            detail = f"{checked.kind.value} target {checked.target_percent}%: {checked.title}"
            self._audit_event(creator, "audit_topic.add", checked.topic_id, detail)
        return self.get_topic(checked.topic_id)

    def get_topic(self, topic_id: str) -> AuditTopic:
        return self._get("audit_topics", topic_id, "audit_topic_not_found", AuditTopic)

    def list_topics(self, *, kind: AuditTopicKind | None = None,
                    limit: int = 100, offset: int = 0) -> tuple[AuditTopic, ...]:
        return self._page("audit_topics", {"kind": kind}, "topic_id", AuditTopic,
                          limit=limit, offset=offset)

    def add_cycle(self, cycle: AuditCycle, *, actor: str) -> AuditCycle:
        checked = validate_cycle(cycle)
        if checked.status is not CycleStatus.PLANNED:
            block("a new audit cycle starts planned", "audit_cycle_must_start_planned")
        with self._write(actor) as planner:
            topic = self.get_topic(checked.topic_id)
            if checked.hospital_id is not None and not self._exists(
                    "SELECT 1 FROM hospitals WHERE hospital_id = ?", (checked.hospital_id,)):
                block(f"hospital {checked.hospital_id} not found", "hospital_not_found")
            if checked.previous_cycle_id is not None:
                previous = self.get_cycle(checked.previous_cycle_id)
                if previous.topic_id != topic.topic_id:
                    reject("the previous cycle audits a different topic",
                           "audit_topics_differ")
                if previous.period_end >= checked.period_start:
                    reject("a re-audit period starts after the previous cycle ends",
                           "reaudit_period_overlaps")
            self._require_new("audit_cycles", checked.cycle_id, "duplicate_audit_cycle")
            self._insert("audit_cycles", checked)
            detail = (f"{topic.topic_id} {checked.period_start}..{checked.period_end}"
                      f" sample {checked.target_sample_size}: {checked.sample_criteria}")
            self._audit_event(planner, "audit_cycle.add", checked.cycle_id, detail)
        return self.get_cycle(checked.cycle_id)

    def get_cycle(self, cycle_id: str) -> AuditCycle:
        return self._get("audit_cycles", cycle_id, "audit_cycle_not_found", AuditCycle)

    def list_cycles(self, *, topic_id: str | None = None, status: CycleStatus | None = None,
                    limit: int = 100, offset: int = 0) -> tuple[AuditCycle, ...]:
        filters: dict[str, object] = {"topic_id": topic_id, "status": status}
        return self._page("audit_cycles", filters, "period_start, cycle_id", AuditCycle,
                          limit=limit, offset=offset)

    def cases_for(self, cycle_id: str) -> tuple[AuditCase, ...]:
        self.get_cycle(cycle_id)
        return self._page("audit_cases", {"cycle_id": cycle_id}, "assessed_at, case_id",
                          AuditCase, limit=1000)

    def findings_for(self, cycle_id: str) -> tuple[AuditFinding, ...]:
        rows = self._query(
            "SELECT f.* FROM audit_findings f JOIN audit_cases c ON c.case_id = f.case_id"
            " WHERE c.cycle_id = ? ORDER BY f.case_id, f.criterion", (cycle_id,))
        return tuple(from_row(AuditFinding, row) for row in rows)

    def add_case(self, case: AuditCase, findings: tuple[AuditFinding, ...],
                 *, actor: str) -> AuditCase:
        with self._write(actor, case.assessed_at) as assessor:
            cycle = self.get_cycle(case.cycle_id)
            if cycle.status not in (CycleStatus.PLANNED, CycleStatus.COLLECTING):
                block(f"cycle {cycle.cycle_id} is {cycle.status.value}; cases are closed",
                      "audit_cycle_not_collecting")
            topic = self.get_topic(cycle.topic_id)
            checked, judged = validate_case(case, findings, topic)
            self._require_new("audit_cases", checked.case_id, "duplicate_audit_case")
            if self._exists("SELECT 1 FROM audit_cases WHERE cycle_id = ? AND case_ref = ?",
                            (cycle.cycle_id, checked.case_ref)):
                block(f"case ref {checked.case_ref} already sampled in {cycle.cycle_id}",
                      "duplicate_case_ref")
            self._insert("audit_cases", checked)
            for finding in judged:
                self._insert("audit_findings", finding)
            if cycle.status is CycleStatus.PLANNED:
                self._move(cycle, CycleStatus.COLLECTING)
                self._audit_event(assessor, "audit_cycle.collecting", cycle.cycle_id,
                                  checked.case_id)
            detail = f"{cycle.cycle_id} ref {checked.case_ref}: " + ", ".join(
                f"{item.criterion}={item.outcome.value}" for item in judged)
            self._audit_event(assessor, "audit_case.add", checked.case_id, detail)
        return self._get("audit_cases", case.case_id.strip(), "audit_case_not_found", AuditCase)

    def compliance_for(self, cycle_id: str) -> CycleCompliance:
        cycle = self.get_cycle(cycle_id)
        return compliance(self.get_topic(cycle.topic_id), cycle,
                          self.findings_for(cycle_id), cases=len(self.cases_for(cycle_id)))

    def sample_candidates(self, cycle_id: str, *, limit: int = 100) -> tuple[SampleCandidate, ...]:
        """Next unsampled records in the cycle period, oldest first."""
        validate_page(limit, 0)
        cycle = self.get_cycle(cycle_id)
        if cycle.sample_source is SampleSource.MANUAL_CASES:
            block(f"cycle {cycle_id} samples manual cases; there is no record list",
                  "audit_sample_manual")
        bounds = (cycle.period_start.isoformat(), cycle.period_end.isoformat())
        if cycle.sample_source is SampleSource.TRANSFUSION_RECORDS:
            sql = ("SELECT transfusion_id AS source_id, recipient_ref AS case_ref,"
                   " substr(transfused_at, 1, 10) AS occurred_on FROM transfusions"
                   " WHERE substr(transfused_at, 1, 10) BETWEEN ? AND ?")
            order = "transfused_at, transfusion_id"
            hospital = " AND hospital_id = ?"
        else:
            sql = ("SELECT crossmatch_id AS source_id, patient_ref AS case_ref,"
                   " substr(performed_at, 1, 10) AS occurred_on FROM crossmatches"
                   " WHERE substr(performed_at, 1, 10) BETWEEN ? AND ?")
            order = "performed_at, crossmatch_id"
            hospital = ""  # crossmatches carry no hospital of their own
        params: tuple[object, ...] = bounds
        if cycle.hospital_id is not None and hospital:
            sql += hospital
            params = (*bounds, cycle.hospital_id)
        sql += (" AND source_id NOT IN (SELECT source_record_id FROM audit_cases"
                " WHERE cycle_id = ? AND source_record_id IS NOT NULL)")
        rows = self._query(f"{sql} ORDER BY {order} LIMIT ?", (*params, cycle_id, limit))
        return tuple(SampleCandidate(str(row["source_id"]), str(row["case_ref"]),
                                     date.fromisoformat(str(row["occurred_on"])))
                     for row in rows)

    def analyse_cycle(self, cycle_id: str, *, actor: str, at: datetime) -> CycleCompliance:
        """Move collecting -> analysing and return exact compliance.

        Re-analysing an analysing/action/closed cycle just reports:
        the findings are frozen once collection ends, so the answer
        cannot drift between the meeting and the re-audit.
        """
        cycle = self.get_cycle(cycle_id)
        if cycle.status is CycleStatus.PLANNED:
            block(f"cycle {cycle_id} has no sampled cases yet", "audit_cycle_no_cases")
        if cycle.status is CycleStatus.COLLECTING:
            with self._write(actor, at) as analyst:
                if not self.cases_for(cycle_id):
                    block(f"cycle {cycle_id} has no sampled cases yet", "audit_cycle_no_cases")
                self._move(cycle, CycleStatus.ANALYSING)
                result = self.compliance_for(cycle_id)
                detail = (f"{result.cases} cases, overall {result.overall}"
                          f" against target {result.target}")
                self._audit_event(analyst, "audit_cycle.analyse", cycle_id, detail)
        return self.compliance_for(cycle_id)

    def actions_for(self, cycle_id: str) -> tuple[AuditActionPlan, ...]:
        self.get_cycle(cycle_id)
        return self._page("audit_action_plans", {"cycle_id": cycle_id}, "due_date, action_id",
                          AuditActionPlan, limit=1000)

    def add_action_plan(self, plan: AuditActionPlan, *, actor: str) -> AuditActionPlan:
        with self._write(actor) as planner:
            cycle = self.get_cycle(plan.cycle_id)
            if cycle.status not in (CycleStatus.ANALYSING, CycleStatus.ACTION):
                block(f"cycle {cycle.cycle_id} is {cycle.status.value}; analyse it first",
                      "audit_cycle_not_analysed")
            checked = validate_action_plan(plan, self.get_topic(cycle.topic_id))
            if checked.due_date < cycle.period_end:
                reject("an action due date cannot precede the audited period end",
                       "audit_action_due_before_period")
            checked = self._link_capa(checked)
            self._require_new("audit_action_plans", checked.action_id, "duplicate_audit_action")
            self._insert("audit_action_plans", checked)
            if cycle.status is CycleStatus.ANALYSING:
                self._move(cycle, CycleStatus.ACTION)
                self._audit_event(planner, "audit_cycle.action", cycle.cycle_id,
                                  checked.action_id)
            detail = f"{cycle.cycle_id}: {checked.description}"
            if checked.capa_id:
                detail += f" (CAPA {checked.capa_id})"
            self._audit_event(planner, "audit_action.add", checked.action_id, detail)
        return self._get("audit_action_plans", plan.action_id.strip(),
                         "audit_action_not_found", AuditActionPlan)

    def _link_capa(self, plan: AuditActionPlan) -> AuditActionPlan:
        """Agree a CAPA link with quality records, deriving its NC."""
        quality = QualityStore(self._store)
        if plan.capa_id is not None:
            capa = quality.get_capa_action(plan.capa_id)
            if plan.nonconformance_id is not None \
                    and plan.nonconformance_id != capa.nonconformance_id:
                reject(f"CAPA {plan.capa_id} answers {capa.nonconformance_id},"
                       f" not {plan.nonconformance_id}", "audit_capa_mismatch")
            return replace(plan, nonconformance_id=capa.nonconformance_id)
        if plan.nonconformance_id is not None:
            quality.get_nonconformance(plan.nonconformance_id)
        return plan

    def close_cycle(self, cycle_id: str, *, actor: str, at: datetime,
                    conclusion: str) -> AuditCycle:
        with self._write(actor, at) as closer:
            cycle = self.get_cycle(cycle_id)
            result = self.compliance_for(cycle_id)
            if result.below_target and not self.actions_for(cycle_id):
                block(f"cycle {cycle_id} is below target ({result.overall} < {result.target})"
                      " with no action plan", "audit_action_plan_required")
            closed = validate_cycle(replace(cycle.transition_to(CycleStatus.CLOSED),
                                            conclusion=conclusion.strip(), closed_at=at))
            self._update("audit_cycles", cycle_id, {
                "status": closed.status.value, "conclusion": closed.conclusion,
                "closed_at": format_datetime(at)})
            detail = f"overall {result.overall} vs target {result.target}: {conclusion.strip()}"
            self._audit_event(closer, "audit_cycle.close", cycle_id, detail)
        return self.get_cycle(cycle_id)

    def previous_cycle(self, cycle: AuditCycle) -> AuditCycle | None:
        """The cycle this one re-audits: named, else latest earlier peer."""
        if cycle.previous_cycle_id is not None:
            return self.get_cycle(cycle.previous_cycle_id)
        rows = self._query(
            "SELECT * FROM audit_cycles WHERE topic_id = ? AND cycle_id != ?"
            " AND period_end < ? ORDER BY period_end DESC, cycle_id DESC LIMIT 1",
            (cycle.topic_id, cycle.cycle_id, cycle.period_start.isoformat()))
        return from_row(AuditCycle, rows[0]) if rows else None

    def compare(self, cycle_id: str,
                previous_cycle_id: str | None = None) -> CycleComparison:
        cycle = self.get_cycle(cycle_id)
        previous = (self.get_cycle(previous_cycle_id) if previous_cycle_id
                    else self.previous_cycle(cycle))
        if previous is None:
            block(f"cycle {cycle_id} has no previous cycle to compare against",
                  "audit_no_previous_cycle")
        return compare_cycles(self.compliance_for(cycle_id),
                              self.compliance_for(previous.cycle_id))

    def _move(self, cycle: AuditCycle, target: CycleStatus) -> AuditCycle:
        moved = validate_cycle(cycle.transition_to(target))
        self._update("audit_cycles", cycle.cycle_id, {"status": moved.status.value})
        return moved
