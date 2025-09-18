"""Persistence for red-cell exchange plans and sessions.

Every write checks its rules inside the same transaction as the
insert and its audit row, under a non-blank actor. A session names
a registered, active apheresis machine -- the same registry donor
appointments and therapeutic sessions use -- and belongs to the
plan's patient; recording one never rewrites the plan it was judged
against, so a missed target stays visible in the summary.
"""

from __future__ import annotations

from dataclasses import replace

from veinline import exchange as ex
from veinline.apheresis import MachineStatus
from veinline.apheresis_store import ApheresisStore
from veinline.failures import block, missing
from veinline.repository import Repository


class ExchangeStore(Repository):
    """Exchange plans and sessions over a shared store."""

    def get_plan(self, plan_id: str) -> ex.ExchangePlan:
        return self._get("exchange_plans", plan_id.strip(), "exchange_plan_not_found",
                         ex.ExchangePlan)

    def add_plan(self, plan: ex.ExchangePlan, *, actor: str) -> ex.ExchangePlan:
        """Store a plan after proving its arithmetic from its inputs."""
        with self._write(actor, at=plan.created_at) as creator:
            stored = ex.validate_plan(replace(plan, created_by=creator))
            self._require_new("exchange_plans", stored.plan_id, "duplicate_exchange_plan")
            self._insert("exchange_plans", stored)
            self._audit_event(creator, "exchange_plan.add", stored.plan_id,
                              f"{stored.patient_ref} {stored.indication.value} "
                              f"HbS {stored.initial_hbs}->{stored.target_hbs} "
                              f"FCR {stored.fraction_remaining} "
                              f"{stored.units_required} units sickle-negative "
                              f"{stored.match_level.value}")
        return stored

    def list_plans(self, *, patient_ref: str | None = None, limit: int = 100,
                   offset: int = 0) -> tuple[ex.ExchangePlan, ...]:
        return self._page("exchange_plans", {"patient_ref": patient_ref},
                          "planned_on, plan_id", ex.ExchangePlan,
                          limit=limit, offset=offset)

    def get_session(self, session_id: str) -> ex.ExchangeSession:
        return self._get("exchange_sessions", session_id.strip(),
                         "exchange_session_not_found", ex.ExchangeSession)

    def list_sessions(self, *, plan_id: str | None = None,
                      patient_ref: str | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[ex.ExchangeSession, ...]:
        if plan_id is not None:
            self.get_plan(plan_id)
        filters: dict[str, object] = {"plan_id": plan_id, "patient_ref": patient_ref}
        return self._page("exchange_sessions", filters, "performed_at, session_id",
                          ex.ExchangeSession, limit=limit, offset=offset)

    def record_session(self, session: ex.ExchangeSession, *,
                       actor: str) -> tuple[ex.ExchangeSession, ex.SessionAssessment]:
        """Record a performed exchange and assess it against its plan.

        The patient is the plan's patient, the machine must be
        active, and the session cannot predate the plan that
        prescribed it. A missed target is recorded, not refused:
        the assessment returned beside the session carries the
        verdict the CLI turns into its exit code.
        """
        with self._write(actor, at=session.performed_at) as recorder:
            plan = self.get_plan(session.plan_id)
            if session.patient_ref and session.patient_ref != plan.patient_ref:
                block(f"plan {plan.plan_id} is for {plan.patient_ref}, "
                      f"not {session.patient_ref}", "session_patient_mismatch")
            if session.performed_at < plan.created_at:
                block(f"session at {session.performed_at.isoformat()} predates plan "
                      f"{plan.plan_id} created {plan.created_at.isoformat()}",
                      "session_before_plan")
            machine = ApheresisStore(self._store).get_machine(session.machine_id)
            if machine.status is not MachineStatus.ACTIVE:
                block(f"machine {machine.machine_id} is {machine.status.value}, not active",
                      "machine_not_active")
            stored = ex.validate_session(replace(session, patient_ref=plan.patient_ref,
                                                 recorded_by=recorder))
            self._require_new("exchange_sessions", stored.session_id,
                              "duplicate_exchange_session")
            self._insert("exchange_sessions", stored)
            assessment = ex.assess_session(plan, stored)
            verdict = "target met" if assessment.target_met else (
                "target not met: " + ", ".join(assessment.reason_codes))
            self._audit_event(recorder, "exchange_session.record", stored.session_id,
                              f"{plan.plan_id} {stored.units_used} units "
                              f"{stored.processed_ml}ml processed on "
                              f"{stored.machine_id}, {verdict}")
        return stored, assessment

    def summary(self, patient_ref: str) -> ex.ExchangeSummary:
        """One patient's exchange history; unknown patients refuse."""
        plans = self.list_plans(patient_ref=patient_ref.strip(), limit=1000)
        if not plans:
            missing(f"patient {patient_ref.strip()} has no exchange plans",
                    "exchange_patient_not_found")
        sessions = self.list_sessions(patient_ref=patient_ref.strip(), limit=1000)
        return ex.summarise(patient_ref.strip(), plans, sessions)
