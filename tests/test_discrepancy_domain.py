"""Discrepancy domain: exact classification, causes, verdicts, SLA."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import refused
from veinline import discrepancy as dc
from veinline.blood import AboGroup, BloodGroup

OPENED = datetime(2027, 1, 10, 9, 0, tzinfo=timezone.utc)


def case(**changes: object) -> dc.DiscrepancyCase:
    """A concordant A-positive grouping, varied per scenario."""
    values: dict[str, object] = {"case_id": "DIS-1", "patient_ref": "PAT-9",
        "sample_id": "SMP-1", "opened_at": OPENED, "age_years": 40, "anti_a": 4,
        "anti_b": 0, "anti_d": 4, "anti_a1": 4, "anti_ab": 4, "a1_cells": 0,
        "b_cells": 3, "o_cells": 0}
    values.update(changes)
    return dc.DiscrepancyCase(**values)  # type: ignore[arg-type]


def patterns(**changes: object) -> tuple[str, ...]:
    return tuple(pattern.value for pattern in dc.analyse(case(**changes)).patterns)


def top_cause(**changes: object) -> tuple[str, int]:
    cause = dc.analyse(case(**changes)).causes[0]
    return cause.cause.value, cause.score


def test_concordant_groups_assign_exactly() -> None:
    analysis = dc.analyse(case())
    assert (analysis.forward_abo, analysis.reverse_abo) == (AboGroup.A, AboGroup.A)
    assert analysis.patterns == (dc.Pattern.CONCORDANT,)
    assert analysis.assigned_group is BloodGroup.A_POS and analysis.resolved
    assert analysis.assignment_basis == "forward_reverse_concordant"
    assert analysis.causes == () and analysis.recommended_steps == ()
    assert (analysis.components.red_cell_group, analysis.components.plasma_group) == ("A+", "A")
    group_o = dc.analyse(case(anti_a=0, anti_d=0, anti_a1=0, anti_ab=0,
                              a1_cells=4, b_cells=4))
    assert group_o.assigned_group is BloodGroup.O_NEG
    group_ab = dc.analyse(case(anti_b=4, b_cells=0))
    assert group_ab.assigned_group is BloodGroup.AB_POS
    group_b = dc.analyse(case(anti_a=0, anti_b=4, anti_a1=0, a1_cells=3, b_cells=0))
    assert group_b.assigned_group is BloodGroup.B_POS


def test_missing_and_weak_antibody_rank_age_and_deficiency() -> None:
    assert patterns(b_cells=0) == ("missing_antibody",)
    assert dc.analyse(case(b_cells=0)).anomalies == ("missing_anti_b_antibody",)
    assert top_cause(b_cells=0, age_years=80) == ("age_related_antibody_loss", 45)
    assert top_cause(b_cells=0, age_years=0) == ("age_related_antibody_loss", 45)
    assert patterns(b_cells=1) == ("weak_antibody",)
    assert top_cause(b_cells=1, hypogammaglobulinaemia=True) == (
        "hypogammaglobulinaemia", 80)
    analysis = dc.analyse(case(b_cells=0, age_years=80))
    assert analysis.assigned_group is None and analysis.reason_codes == ("group_unassigned",)
    assert [step.value for step in analysis.recommended_steps] == [
        "historical_group_check", "repeat_washed_cells",
        "room_temperature_incubation", "lectin_anti_a1", "genotyping_referral"]
    # Unresolved: O red cells (D is strong, so O+), AB plasma.
    assert (analysis.components.red_cell_group, analysis.components.plasma_group,
            analysis.components.platelet_group, analysis.components.basis) == (
                "O+", "AB", "AB", "unresolved_safe_default")


def test_weak_and_missing_antigen_rank_subgroup() -> None:
    # A2 subgroup with anti-A1: weak anti-A, silent lectin, A1 cells react.
    analysis = dc.analyse(case(anti_a=2, anti_a1=0, a1_cells=1))
    assert [p.value for p in analysis.patterns] == ["weak_antigen", "extra_reaction"]
    assert analysis.anomalies == ("weak_anti_a", "extra_anti_a_antibody")
    assert top_cause(anti_a=2, anti_a1=0, a1_cells=1) == ("subgroup", 50)
    assert dc.StepKind.LECTIN_H in analysis.recommended_steps
    assert dc.StepKind.SECRETOR_SALIVA in analysis.recommended_steps
    # Anti-A,B still catches the subgroup anti-A missed entirely.
    missing = dc.analyse(case(anti_a=0, anti_a1=0))
    assert missing.candidate_abo is AboGroup.A
    assert [p.value for p in missing.patterns] == ["missing_antigen"]
    assert missing.anomalies == ("missing_anti_a",)


def test_extra_reactions_rank_acquired_b_cold_and_rouleaux() -> None:
    acquired = dc.analyse(case(anti_b=1, sepsis_or_malignancy=True))
    assert acquired.candidate_abo is AboGroup.A
    assert [p.value for p in acquired.patterns] == ["extra_reaction"]
    assert acquired.anomalies == ("extra_anti_b",)
    assert (acquired.causes[0].cause.value, acquired.causes[0].score) == ("acquired_b", 80)
    cold = dc.analyse(case(a1_cells=2, o_cells=2, autocontrol=2))
    assert cold.anomalies == ("extra_anti_a_antibody", "extra_o_cells", "extra_autocontrol")
    assert [(c.cause.value, c.score) for c in cold.causes] == [
        ("cold_autoantibody", 45), ("rouleaux", 30)]
    rouleaux = dc.analyse(case(anti_b=1, a1_cells=1, o_cells=1, autocontrol=1,
                               paraproteinaemia=True))
    assert rouleaux.causes[0].cause.value == "rouleaux"
    assert rouleaux.causes[0].score == 75


def test_mixed_field_ranks_chimerism_and_bombay_and_weak_d() -> None:
    mixed = {"anti_a": 2, "anti_a1": 2, "a1_cells": 4, "b_cells": 4, "mixed_field": ("anti_a",)}
    analysis = dc.analyse(case(**mixed, recent_transfusion=True))
    assert dc.Pattern.MIXED_FIELD in analysis.patterns
    assert (analysis.causes[0].cause.value, analysis.causes[0].score) == (
        "recent_transfusion_chimerism", 65)
    assert top_cause(**mixed, hsct=True) == ("hsct_chimerism", 65)
    bombay = dc.analyse(case(anti_a=0, anti_b=0, anti_a1=0, anti_ab=0,
                             a1_cells=4, b_cells=4, o_cells=4))
    assert bombay.causes[0].cause.value == "bombay_phenotype"
    assert dc.StepKind.LECTIN_H in bombay.recommended_steps
    weak_d = dc.analyse(case(anti_d=1))
    assert [p.value for p in weak_d.patterns] == ["weak_antigen"]
    assert weak_d.anomalies == ("weak_anti_d",)
    assert top_cause(anti_d=1) == ("rhd_variant", 60)
    # Weak D is unresolved Rh: O-negative red cells, AB plasma.
    assert weak_d.assigned_group is None
    assert weak_d.components.red_cell_group == "O-"
    assert dc.StepKind.SECRETOR_SALIVA not in weak_d.recommended_steps
    assert weak_d.recommended_steps[-1] is dc.StepKind.GENOTYPING


def test_assignment_only_when_resolved_or_historical_agrees() -> None:
    historical = dc.analyse(case(b_cells=0, historical_group=BloodGroup.A_POS))
    assert historical.assigned_group is BloodGroup.A_POS
    assert historical.assignment_basis == "historical_forward_agreement"
    assert historical.recommended_steps == ()
    # Historical AB does not agree with a clean forward A: no assignment.
    disagree = dc.analyse(case(b_cells=0, historical_group=BloodGroup.AB_POS))
    assert disagree.assigned_group is None
    # Weak forward antigen is not a clean forward group.
    weak = dc.analyse(case(anti_a=2, b_cells=0, historical_group=BloodGroup.A_POS))
    assert weak.assigned_group is None
    # Mixed field is not a clean forward group either.
    mixed = dc.analyse(case(b_cells=0, mixed_field=("anti_a",),
                            historical_group=BloodGroup.A_POS))
    assert mixed.assigned_group is None
    # Rh must agree too.
    rh = dc.analyse(case(b_cells=0, historical_group=BloodGroup.A_NEG))
    assert rh.assigned_group is None
    step = dc.ResolutionStep(step_id="STEP-1", case_id="DIS-1",
                             kind=dc.StepKind.GENOTYPING,
                             finding=dc.Finding.GENOTYPE_CONFIRMED,
                             performed_at=OPENED, suggested_group=BloodGroup.A_POS)
    resolved = dc.analyse(case(b_cells=0), (step,))
    assert resolved.assigned_group is BloodGroup.A_POS
    assert resolved.assignment_basis == "step_genotyping_referral"
    inconclusive = dc.ResolutionStep(
        step_id="STEP-2", case_id="DIS-1", kind=dc.StepKind.REPEAT_WASHED,
        finding=dc.Finding.INCONCLUSIVE, performed_at=OPENED)
    pending = dc.analyse(case(b_cells=0), (inconclusive,))
    assert pending.assigned_group is None
    assert dc.StepKind.REPEAT_WASHED not in pending.recommended_steps


def test_validation_and_status_machine() -> None:
    refused("discrepancy_grade_out_of_range", lambda: dc.validate_case(case(anti_a=5)))
    refused("discrepancy_grade_out_of_range", lambda: dc.validate_case(case(o_cells=-1)))
    refused("discrepancy_age_out_of_range", lambda: dc.validate_case(case(age_years=131)))
    refused("unknown_reaction", lambda: dc.validate_case(case(mixed_field=("anti_c",))))
    refused("discrepancy_mixed_field_without_reaction",
            lambda: dc.validate_case(case(mixed_field=("anti_b",))))
    refused("discrepancy_resolved_before_opened", lambda: dc.validate_case(
        case(resolved_at=OPENED - timedelta(hours=1))))
    refused("discrepancy_closed_before_opened", lambda: dc.validate_case(
        case(closed_at=OPENED - timedelta(hours=1))))
    refused("discrepancy_resolution_incomplete", lambda: dc.validate_case(
        case(status=dc.CaseStatus.RESOLVED)))
    refused("discrepancy_closed_at_required", lambda: dc.validate_case(
        case(status=dc.CaseStatus.CANCELLED)))
    refused("discrepancy_inconclusive_suggests_group", lambda: dc.validate_step(
        dc.ResolutionStep(step_id="S-1", case_id="DIS-1", kind=dc.StepKind.REPEAT_WASHED,
                          finding=dc.Finding.INCONCLUSIVE, performed_at=OPENED,
                          suggested_group=BloodGroup.A_POS)))
    working = dc.move_case(case(), dc.CaseStatus.INVESTIGATING, at=OPENED)
    assert working.status is dc.CaseStatus.INVESTIGATING
    cancelled = dc.move_case(working, dc.CaseStatus.CANCELLED, at=OPENED)
    assert cancelled.closed_at == OPENED
    refused("invalid_discrepancy_case_transition",
            lambda: dc.move_case(cancelled, dc.CaseStatus.INVESTIGATING, at=OPENED))
    refused("discrepancy_moved_before_opened", lambda: dc.move_case(
        case(), dc.CaseStatus.INVESTIGATING, at=OPENED - timedelta(hours=1)))
    assert dc.analyse(cancelled).assignment_basis == "cancelled"
    assert dc.analyse(cancelled).assigned_group is None


def test_sla_clocks_by_priority() -> None:
    urgent = case(priority=dc.Priority.URGENT)
    assert urgent.sla_due_at == OPENED + timedelta(hours=4)
    within = dc.sla(urgent, now=OPENED + timedelta(hours=1))
    assert (within.state, within.remaining_minutes, within.breached) == ("within", 180, False)
    breached = dc.sla(urgent, now=OPENED + timedelta(hours=5))
    assert (breached.state, breached.remaining_minutes, breached.breached) == (
        "breached", -60, True)
    routine = dc.sla(case(), now=OPENED + timedelta(hours=5))
    assert routine.state == "within" and routine.due_at == OPENED + timedelta(hours=24)
    done = case(status=dc.CaseStatus.RESOLVED, assigned_group=BloodGroup.A_POS,
                resolved_at=OPENED + timedelta(hours=2))
    assert dc.sla(done, now=OPENED + timedelta(days=9)).state == "met"
    late = case(status=dc.CaseStatus.RESOLVED, assigned_group=BloodGroup.A_POS,
                resolved_at=OPENED + timedelta(days=2))
    assert dc.sla(late, now=OPENED + timedelta(days=9)).state == "missed"
    cancelled = dc.move_case(case(), dc.CaseStatus.CANCELLED, at=OPENED)
    assert dc.sla(cancelled, now=OPENED + timedelta(days=9)).state == "cancelled"
