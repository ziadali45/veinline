"""Discrepancy persistence: audited cases, guarded resolution, SLA."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, audit_values, refused
from test_discrepancy_domain import OPENED, case
from veinline import discrepancy as dc
from veinline.backup import CURRENT_SCHEMA_VERSION
from veinline.blood import BloodGroup
from veinline.discrepancy_store import DiscrepancyStore
from veinline.store import Store

AT = OPENED + timedelta(hours=1)


def opened(store: Store, **changes: object) -> DiscrepancyStore:
    area = DiscrepancyStore(store)
    area.open_case(case(**changes), at=OPENED, actor=ACTOR)
    return area


def step(
    kind: dc.StepKind, finding: dc.Finding, group: BloodGroup | None = None, step_id: str = "STEP-1"
) -> dc.ResolutionStep:
    return dc.ResolutionStep(
        step_id=step_id,
        case_id="DIS-1",
        kind=kind,
        finding=finding,
        performed_at=AT,
        suggested_group=group,
    )


def test_open_analyse_and_list_round_trip(store: Store) -> None:
    area = opened(
        store,
        b_cells=0,
        age_years=80,
        mixed_field=(),
        historical_group=None,
        priority=dc.Priority.URGENT,
    )
    stored = area.get_case("DIS-1")
    assert stored.status is dc.CaseStatus.OPEN and stored.actor == ACTOR
    assert stored.priority is dc.Priority.URGENT and stored.historical_group is None
    analysis = area.analysis("DIS-1")
    assert analysis.patterns == (dc.Pattern.MISSING_ANTIBODY,)
    assert analysis.assigned_group is None
    assert [
        item.case_id for item in area.list_cases(patient_ref="PAT-9", status=dc.CaseStatus.OPEN)
    ] == ["DIS-1"]
    assert area.list_cases(patient_ref="PAT-404") == ()
    assert audit_values(store, "action") == ["discrepancy.case"]
    assert store.schema_version == CURRENT_SCHEMA_VERSION


def test_step_starts_investigation_and_resolve_is_guarded(store: Store) -> None:
    area = opened(store, b_cells=0)
    # No group is proven yet: signing one off is refused, not stored.
    refused(
        "discrepancy_group_not_proven",
        lambda: area.resolve("DIS-1", BloodGroup.A_POS, at=AT, actor=ACTOR),
    )
    recorded = area.record_step(
        step(dc.StepKind.REPEAT_WASHED, dc.Finding.INCONCLUSIVE), at=AT, actor=ACTOR
    )
    assert recorded.actor == ACTOR
    assert area.get_case("DIS-1").status is dc.CaseStatus.INVESTIGATING
    refused(
        "duplicate_discrepancy_step",
        lambda: area.record_step(
            step(dc.StepKind.REPEAT_WASHED, dc.Finding.INCONCLUSIVE, step_id="STEP-2"),
            at=AT,
            actor=ACTOR,
        ),
    )
    area.record_step(
        step(
            dc.StepKind.GENOTYPING,
            dc.Finding.GENOTYPE_CONFIRMED,
            BloodGroup.A_POS,
            step_id="STEP-3",
        ),
        at=AT,
        actor=ACTOR,
    )
    assert area.analysis("DIS-1").assigned_group is BloodGroup.A_POS
    # A step suggesting A+ does not prove B+.
    refused(
        "discrepancy_group_not_proven",
        lambda: area.resolve("DIS-1", BloodGroup.B_POS, at=AT, actor=ACTOR),
    )
    resolved = area.resolve("DIS-1", BloodGroup.A_POS, at=AT, actor=ACTOR)
    assert resolved.status is dc.CaseStatus.RESOLVED
    assert resolved.assigned_group is BloodGroup.A_POS
    assert resolved.resolution_basis == "step_genotyping_referral"
    assert resolved.resolved_at == AT
    refused(
        "discrepancy_case_not_accepting_steps",
        lambda: area.record_step(
            step(dc.StepKind.LECTIN_H, dc.Finding.INCONCLUSIVE, step_id="STEP-4"),
            at=AT,
            actor=ACTOR,
        ),
    )
    closed = area.close("DIS-1", at=AT, actor=ACTOR)
    assert closed.status is dc.CaseStatus.CLOSED and closed.closed_at == AT
    assert area.analysis("DIS-1").assigned_group is BloodGroup.A_POS
    actions = audit_values(store, "action")
    assert actions.count("discrepancy.step") == 2
    assert actions.count("discrepancy.status") == 3


def test_historical_agreement_resolves_without_steps(store: Store) -> None:
    area = opened(store, b_cells=0, historical_group=BloodGroup.A_POS)
    resolved = area.resolve("DIS-1", BloodGroup.A_POS, at=AT, actor=ACTOR)
    assert resolved.resolution_basis == "historical_forward_agreement"
    assert area.steps("DIS-1") == ()


def test_open_begin_cancel_and_refusals(store: Store) -> None:
    area = opened(store)
    refused("duplicate_discrepancy_case", lambda: area.open_case(case(), at=OPENED, actor=ACTOR))
    refused(
        "discrepancy_case_not_open",
        lambda: area.open_case(
            case(case_id="DIS-2", status=dc.CaseStatus.INVESTIGATING), at=OPENED, actor=ACTOR
        ),
    )
    refused("discrepancy_case_not_found", lambda: area.get_case("DIS-404"))
    refused("blank_actor", lambda: area.begin("DIS-1", at=AT, actor=" "))
    begun = area.begin("DIS-1", at=AT, actor=ACTOR)
    assert begun.status is dc.CaseStatus.INVESTIGATING
    refused(
        "discrepancy_step_before_opened",
        lambda: area.record_step(
            step(dc.StepKind.REPEAT_WASHED, dc.Finding.INCONCLUSIVE),
            at=OPENED - timedelta(hours=1),
            actor=ACTOR,
        ),
    )
    cancelled = area.cancel("DIS-1", at=AT, actor=ACTOR)
    assert cancelled.status is dc.CaseStatus.CANCELLED
    assert area.analysis("DIS-1").assigned_group is None
    refused("invalid_discrepancy_case_transition", lambda: area.close("DIS-1", at=AT, actor=ACTOR))


def test_overdue_lists_only_breached_unresolved(store: Store) -> None:
    area = opened(store, priority=dc.Priority.URGENT)
    area.open_case(case(case_id="DIS-2", sample_id="SMP-2"), at=OPENED, actor=ACTOR)
    assert area.overdue(now=OPENED + timedelta(hours=3)) == ()
    breached = area.overdue(now=OPENED + timedelta(hours=5))
    assert [item.case_id for item in breached] == ["DIS-1"]
    area.cancel("DIS-1", at=AT, actor=ACTOR)
    assert area.overdue(now=OPENED + timedelta(days=3))[0].case_id == "DIS-2"
