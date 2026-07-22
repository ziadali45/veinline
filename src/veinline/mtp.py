"""Massive transfusion protocol records and pack summaries.

Activation criteria, pack planning, and lab targets live in
veinline.mtp_assessment and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject

# Outside these bands a vital sign is a capture error (wrong unit,
# transposed digits), not a bleeding patient, so it is refused rather
from veinline.mtp_assessment import (
    ABC_ACTIVATION_SCORE,
    ABC_HEART_RATE_AT_OR_ABOVE,
    ABC_SBP_AT_OR_BELOW,
    CALCIUM_EVERY_RED_CELLS,
    DEACTIVATION_MAX_HEART_RATE,
    DEACTIVATION_MAX_SHOCK_INDEX,
    DEACTIVATION_MIN_SYSTOLIC_BP,
    FIBRINOGEN_FROM_PACK,
    FIBRINOGEN_TARGET_G_L,
    HB_TARGET_G_L,
    INR_TARGET,
    IONISED_CALCIUM_TARGET_MMOL_L,
    MAX_PACKS_PLANNED,
    PACK_PLASMA,
    PACK_PLATELET_DOSES,
    PACK_RED_CELLS,
    PLATELET_DOSE_EQUIVALENTS,
    PLATELET_TARGET_10E9_L,
    SHOCK_INDEX_ACTIVATION,
    ActivationAssessment,
    ActivationVerdict,
    AdjunctDue,
    AdjunctKind,
    DeactivationVerdict,
    LabFinding,
    LabPanel,
    LabVerdict,
    Mechanism,
    PackPlan,
    abc_criteria,
    adjunct_schedule,
    adjuncts_for_pack,
    assess_activation,
    assess_deactivation,
    evaluate_labs,
    parse_exact,
    plan_pack,
    plan_packs,
    shock_index,
    validate_assessment,
    validate_lab_panel,
)
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

__all__ = [
    "ABC_ACTIVATION_SCORE",
    "ABC_HEART_RATE_AT_OR_ABOVE",
    "ABC_SBP_AT_OR_BELOW",
    "CALCIUM_EVERY_RED_CELLS",
    "DEACTIVATION_MAX_HEART_RATE",
    "DEACTIVATION_MAX_SHOCK_INDEX",
    "DEACTIVATION_MIN_SYSTOLIC_BP",
    "FIBRINOGEN_FROM_PACK",
    "FIBRINOGEN_TARGET_G_L",
    "HB_TARGET_G_L",
    "INR_TARGET",
    "IONISED_CALCIUM_TARGET_MMOL_L",
    "MAX_PACKS_PLANNED",
    "PACK_PLASMA",
    "PACK_PLATELET_DOSES",
    "PACK_RED_CELLS",
    "PLATELET_DOSE_EQUIVALENTS",
    "PLATELET_TARGET_10E9_L",
    "RATIO_COMPLIANT_HIGH",
    "RATIO_COMPLIANT_LOW",
    "SHOCK_INDEX_ACTIVATION",
    "Activation",
    "ActivationAssessment",
    "ActivationStatus",
    "ActivationVerdict",
    "AdjunctDue",
    "AdjunctKind",
    "ComponentTotals",
    "DeactivationVerdict",
    "LabFinding",
    "LabPanel",
    "LabVerdict",
    "Mechanism",
    "PackIssue",
    "PackPlan",
    "PackSummary",
    "abc_criteria",
    "adjunct_schedule",
    "adjuncts_for_pack",
    "assess_activation",
    "assess_deactivation",
    "evaluate_labs",
    "parse_exact",
    "plan_pack",
    "plan_packs",
    "shock_index",
    "summarise_packs",
    "validate_activation",
    "validate_assessment",
    "validate_lab_panel",
    "validate_pack_issue",
]

class ActivationStatus(ParseableEnum):
    ACTIVE = "active"
    DEACTIVATED = "deactivated"


@dataclass(frozen=True)
class Activation(Noted):
    """One MTP activation, from criteria (or override) to deactivation."""

    activation_id: str
    patient_ref: str
    mechanism: Mechanism
    systolic_bp: int
    heart_rate: int
    fast_positive: bool
    abc_score: int
    shock_index: Fraction
    status: ActivationStatus
    activated_at: datetime
    activated_by: str
    override_reason: str = ""
    deactivated_at: datetime | None = None
    deactivated_by: str = ""
    deactivation_reason: str = ""


def validate_activation(activation: Activation) -> Activation:
    """Normalise an activation, refusing scores its vitals contradict."""
    verdict = assess_activation(ActivationAssessment(
        activation.patient_ref, activation.mechanism, activation.systolic_bp,
        activation.heart_rate, activation.fast_positive))
    if activation.abc_score != verdict.abc_score or activation.shock_index != verdict.shock_index:
        reject("recorded ABC score/shock index do not match the recorded vitals",
               "inconsistent_activation_score")
    require_aware(activation.activated_at)
    if activation.deactivated_at is not None:
        require_aware(activation.deactivated_at)
        if activation.deactivated_at < activation.activated_at:
            reject("deactivated_at is before activated_at", "deactivation_before_activation")
    return replace(activation,
                   activation_id=require_identifier(activation.activation_id, "activation_id"),
                   patient_ref=require_identifier(activation.patient_ref, "patient_ref"),
                   activated_by=require_text(activation.activated_by, "actor"),
                   override_reason=activation.override_reason.strip(),
                   deactivated_by=activation.deactivated_by.strip(),
                   deactivation_reason=activation.deactivation_reason.strip(),
                   notes=activation.notes.strip())


@dataclass(frozen=True)
class PackIssue(Noted):
    """One pack issued against an activation, with its final accounting.

    Per component, transfused + returned + wasted may not exceed
    issued; the remainder is unaccounted (still at the bedside or
    unrecorded) and is reported, never silently assumed transfused.
    Platelets are counted in apheresis doses here; ratio maths
    converts doses to unit-equivalents.
    """

    pack_id: str
    activation_id: str
    pack_number: int
    issued_at: datetime
    issued_by: str
    rbc_issued: int
    plasma_issued: int
    platelet_doses_issued: int
    rbc_transfused: int
    plasma_transfused: int
    platelet_doses_transfused: int
    rbc_returned: int = 0
    plasma_returned: int = 0
    platelet_doses_returned: int = 0
    rbc_wasted: int = 0
    plasma_wasted: int = 0
    platelet_doses_wasted: int = 0


def _pack_components(pack: PackIssue) -> tuple[tuple[str, int, int, int, int], ...]:
    return (
        ("red_cells", pack.rbc_issued, pack.rbc_transfused, pack.rbc_returned, pack.rbc_wasted),
        ("plasma", pack.plasma_issued, pack.plasma_transfused,
         pack.plasma_returned, pack.plasma_wasted),
        ("platelet_doses", pack.platelet_doses_issued, pack.platelet_doses_transfused,
         pack.platelet_doses_returned, pack.platelet_doses_wasted),
    )


def validate_pack_issue(pack: PackIssue) -> PackIssue:
    require_aware(pack.issued_at)
    require_int_range(pack.pack_number, "pack_number", minimum=1, maximum=MAX_PACKS_PLANNED)
    for name, issued, transfused, returned, wasted in _pack_components(pack):
        for label, count in (("issued", issued), ("transfused", transfused),
                             ("returned", returned), ("wasted", wasted)):
            require_int_range(count, f"{name}_{label}", minimum=0, maximum=30)
        if transfused + returned + wasted > issued:
            reject(f"{name}: transfused+returned+wasted exceeds issued {issued}",
                   "pack_accounting_exceeds_issued")
    if sum(component[1] for component in _pack_components(pack)) == 0:
        reject("a pack issue must issue at least one component", "empty_pack_issue")
    return replace(pack, pack_id=require_identifier(pack.pack_id, "pack_id"),
                   activation_id=require_identifier(pack.activation_id, "activation_id"),
                   issued_by=require_text(pack.issued_by, "actor"), notes=pack.notes.strip())


# Ratio compliance is judged on what was transfused, not issued: a
# returned plasma unit never reached the patient. The target is the
# pack's exact 1:1:1; the compliant band is the reciprocal pair
# 1/2..2 for plasma:red-cells and platelet-equivalents:red-cells, so
# half or double the balanced amount still counts as balanced care
# while a red-cells-only resuscitation does not.
RATIO_COMPLIANT_LOW = Fraction(1, 2)
RATIO_COMPLIANT_HIGH = Fraction(2)


@dataclass(frozen=True)
class ComponentTotals:
    issued: int = 0
    transfused: int = 0
    returned: int = 0
    wasted: int = 0

    @property
    def unaccounted(self) -> int:
        return self.issued - self.transfused - self.returned - self.wasted


@dataclass(frozen=True)
class PackSummary:
    """Cumulative accounting and exact ratio compliance over packs."""

    pack_count: int
    red_cells: ComponentTotals
    plasma: ComponentTotals
    platelet_doses: ComponentTotals
    platelet_equivalents_transfused: int
    plasma_ratio: Fraction | None
    platelet_ratio: Fraction | None
    ratio_compliant: bool
    wastage_rate: Fraction | None
    return_rate: Fraction | None
    calcium_doses_due: int
    fibrinogen_assessments_due: int

    @property
    def unaccounted(self) -> int:
        return (self.red_cells.unaccounted + self.plasma.unaccounted
                + self.platelet_doses.unaccounted)


def _totals(packs: tuple[PackIssue, ...], index: int) -> ComponentTotals:
    rows = [_pack_components(pack)[index] for pack in packs]
    return ComponentTotals(issued=sum(row[1] for row in rows),
                           transfused=sum(row[2] for row in rows),
                           returned=sum(row[3] for row in rows),
                           wasted=sum(row[4] for row in rows))


def summarise_packs(packs: tuple[PackIssue, ...]) -> PackSummary:
    """Exact cumulative ratios, wastage/return rates, and adjuncts due.

    Wastage and return rates count issued items (a platelet dose is
    one item that can be wasted or returned), while the platelet
    ratio converts transfused doses to unit-equivalents. With no red
    cells transfused there is no ratio to call compliant.
    """
    checked = tuple(validate_pack_issue(pack) for pack in packs)
    red_cells, plasma, platelets = (_totals(checked, 0), _totals(checked, 1),
                                    _totals(checked, 2))
    equivalents = platelets.transfused * PLATELET_DOSE_EQUIVALENTS
    if red_cells.transfused:
        plasma_ratio: Fraction | None = Fraction(plasma.transfused, red_cells.transfused)
        platelet_ratio: Fraction | None = Fraction(equivalents, red_cells.transfused)
    else:
        plasma_ratio = platelet_ratio = None
    compliant = plasma_ratio is not None and platelet_ratio is not None and all(
        RATIO_COMPLIANT_LOW <= ratio <= RATIO_COMPLIANT_HIGH
        for ratio in (plasma_ratio, platelet_ratio))
    issued_items = red_cells.issued + plasma.issued + platelets.issued
    wasted_items = red_cells.wasted + plasma.wasted + platelets.wasted
    returned_items = red_cells.returned + plasma.returned + platelets.returned
    return PackSummary(
        pack_count=len(checked), red_cells=red_cells, plasma=plasma,
        platelet_doses=platelets, platelet_equivalents_transfused=equivalents,
        plasma_ratio=plasma_ratio, platelet_ratio=platelet_ratio,
        ratio_compliant=compliant,
        wastage_rate=Fraction(wasted_items, issued_items) if issued_items else None,
        return_rate=Fraction(returned_items, issued_items) if issued_items else None,
        calcium_doses_due=(1 + red_cells.transfused // CALCIUM_EVERY_RED_CELLS
                           if checked else 0),
        fibrinogen_assessments_due=max(0, len(checked) - 1))
