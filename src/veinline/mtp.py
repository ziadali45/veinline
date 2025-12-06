"""Massive transfusion protocol (MTP): activation, packs, and targets.

Activation is judged on two exact rules, documented here and nowhere
else. The ABC score gives one point each for a penetrating mechanism,
systolic blood pressure at or below 90 mmHg, heart rate at or above
120/min, and a positive FAST examination; a score of at least 2
predicts massive transfusion. Independently, a shock index (heart
rate divided by systolic pressure, kept as an exact ``Fraction``) of
at least 1 also meets criteria, so a blunt-injury patient whose ABC
score is low is not missed while their physiology deteriorates.
Meeting criteria recommends activation; it never activates by itself,
and a clinician may still activate below criteria with a recorded
override reason (see the store), because no score sees the patient.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

# Outside these bands a vital sign is a capture error (wrong unit,
# transposed digits), not a bleeding patient, so it is refused rather
# than scored: a systolic pressure of 9 would otherwise max the ABC.
MIN_SYSTOLIC_BP, MAX_SYSTOLIC_BP = 30, 300
MIN_HEART_RATE, MAX_HEART_RATE = 20, 250
ABC_SBP_AT_OR_BELOW = 90
ABC_HEART_RATE_AT_OR_ABOVE = 120
ABC_ACTIVATION_SCORE = 2
SHOCK_INDEX_ACTIVATION = Fraction(1)


class Mechanism(ParseableEnum):
    PENETRATING = "penetrating"
    BLUNT = "blunt"
    OTHER = "other"


@dataclass(frozen=True)
class ActivationAssessment:
    """The bedside facts activation is judged on; patient is opaque."""

    patient_ref: str
    mechanism: Mechanism
    systolic_bp: int
    heart_rate: int
    fast_positive: bool = False


def validate_assessment(assessment: ActivationAssessment) -> ActivationAssessment:
    require_int_range(assessment.systolic_bp, "systolic_bp",
                      minimum=MIN_SYSTOLIC_BP, maximum=MAX_SYSTOLIC_BP)
    require_int_range(assessment.heart_rate, "heart_rate",
                      minimum=MIN_HEART_RATE, maximum=MAX_HEART_RATE)
    return replace(assessment,
                   patient_ref=require_identifier(assessment.patient_ref, "patient_ref"))


def abc_criteria(assessment: ActivationAssessment) -> tuple[str, ...]:
    """ABC criteria present, in score order; the score is their count."""
    checked = validate_assessment(assessment)
    present = (
        (checked.mechanism is Mechanism.PENETRATING, "penetrating_mechanism"),
        (checked.systolic_bp <= ABC_SBP_AT_OR_BELOW, "systolic_bp_at_or_below_90"),
        (checked.heart_rate >= ABC_HEART_RATE_AT_OR_ABOVE, "heart_rate_at_or_above_120"),
        (checked.fast_positive, "fast_positive"),
    )
    return tuple(code for holds, code in present if holds)


def shock_index(heart_rate: int, systolic_bp: int) -> Fraction:
    """Exact heart-rate/systolic-pressure ratio; never a float."""
    require_int_range(systolic_bp, "systolic_bp",
                      minimum=MIN_SYSTOLIC_BP, maximum=MAX_SYSTOLIC_BP)
    require_int_range(heart_rate, "heart_rate",
                      minimum=MIN_HEART_RATE, maximum=MAX_HEART_RATE)
    return Fraction(heart_rate, systolic_bp)


@dataclass(frozen=True)
class ActivationVerdict:
    """Whether criteria are met, and exactly which rules fired."""

    abc_score: int
    abc_criteria: tuple[str, ...]
    shock_index: Fraction
    criteria_met: bool
    reasons: tuple[str, ...]


def assess_activation(assessment: ActivationAssessment) -> ActivationVerdict:
    criteria = abc_criteria(assessment)
    index = shock_index(assessment.heart_rate, assessment.systolic_bp)
    reasons = tuple(code for holds, code in (
        (len(criteria) >= ABC_ACTIVATION_SCORE, "abc_score_at_least_2"),
        (index >= SHOCK_INDEX_ACTIVATION, "shock_index_at_least_1"),
    ) if holds)
    return ActivationVerdict(len(criteria), criteria, index, bool(reasons), reasons)


# One protocol pack is 6 red-cell units, 6 plasma units, and one
# apheresis platelet dose. A dose carries roughly six pooled platelet
# units, so counting it as six unit-equivalents makes the pack exactly
# 1:1:1 red cells : plasma : platelets; counting the dose as one
# would report a 6:6:1 ratio for the very pack designed to be balanced.
PACK_RED_CELLS = 6
PACK_PLASMA = 6
PACK_PLATELET_DOSES = 1
PLATELET_DOSE_EQUIVALENTS = 6
MAX_PACKS_PLANNED = 20
# Citrate in stored components chelates ionised calcium: a calcium
# adjunct rides with the first pack and again after every four
# red-cell units. Fibrinogen is assessed from the second pack, when
# dilution has had a pack to declare itself, and at every pack after.
CALCIUM_EVERY_RED_CELLS = 4
FIBRINOGEN_FROM_PACK = 2


class AdjunctKind(ParseableEnum):
    CALCIUM = "calcium"
    FIBRINOGEN = "fibrinogen"


@dataclass(frozen=True)
class AdjunctDue:
    """One scheduled adjunct, keyed to cumulative red cells transfused."""

    kind: AdjunctKind
    due_after_red_cells: int
    reason: str


@dataclass(frozen=True)
class PackPlan:
    """Exact composition of one pack and the cumulative plan to it."""

    pack_number: int
    red_cells: int
    plasma: int
    platelet_doses: int
    cumulative_red_cells: int
    cumulative_plasma: int
    cumulative_platelet_doses: int
    adjuncts: tuple[AdjunctDue, ...]

    @property
    def platelet_equivalents(self) -> int:
        return self.platelet_doses * PLATELET_DOSE_EQUIVALENTS

    @property
    def cumulative_platelet_equivalents(self) -> int:
        return self.cumulative_platelet_doses * PLATELET_DOSE_EQUIVALENTS


def _calcium_points(pack_number: int) -> tuple[int, ...]:
    """Cumulative red-cell counts at which calcium falls due in a pack."""
    start = (pack_number - 1) * PACK_RED_CELLS
    points = [0] if pack_number == 1 else []
    points.extend(point for point in range(start + 1, start + PACK_RED_CELLS + 1)
                  if point % CALCIUM_EVERY_RED_CELLS == 0)
    return tuple(points)


def adjuncts_for_pack(pack_number: int) -> tuple[AdjunctDue, ...]:
    require_int_range(pack_number, "pack_number", minimum=1, maximum=MAX_PACKS_PLANNED)
    due = [AdjunctDue(AdjunctKind.CALCIUM, point,
                      "with first pack" if point == 0 else
                      f"after {point} red-cell units (citrate load)")
           for point in _calcium_points(pack_number)]
    if pack_number >= FIBRINOGEN_FROM_PACK:
        due.append(AdjunctDue(AdjunctKind.FIBRINOGEN,
                              (pack_number - 1) * PACK_RED_CELLS,
                              f"assess fibrinogen before pack {pack_number}"))
    return tuple(sorted(due, key=lambda item: (item.due_after_red_cells, item.kind.value)))


def plan_pack(pack_number: int) -> PackPlan:
    """The standard balanced pack; every pack is composed identically."""
    adjuncts = adjuncts_for_pack(pack_number)
    return PackPlan(pack_number, PACK_RED_CELLS, PACK_PLASMA, PACK_PLATELET_DOSES,
                    pack_number * PACK_RED_CELLS, pack_number * PACK_PLASMA,
                    pack_number * PACK_PLATELET_DOSES, adjuncts)


def plan_packs(count: int) -> tuple[PackPlan, ...]:
    require_int_range(count, "pack_count", minimum=1, maximum=MAX_PACKS_PLANNED)
    return tuple(plan_pack(number) for number in range(1, count + 1))


def adjunct_schedule(up_to_pack: int) -> tuple[AdjunctDue, ...]:
    """Every adjunct due from activation through ``up_to_pack``, in order."""
    return tuple(due for plan in plan_packs(up_to_pack) for due in plan.adjuncts)


# Lab-guided targets during MTP. Each line is the point at which the
# named component or adjunct is due; sitting exactly on a line meets
# the target. Fractions keep a fibrinogen of 1.5 g/L from drifting
# either side of its line through binary rounding.
HB_TARGET_G_L = 70
PLATELET_TARGET_10E9_L = 50
FIBRINOGEN_TARGET_G_L = Fraction(3, 2)
INR_TARGET = Fraction(3, 2)
IONISED_CALCIUM_TARGET_MMOL_L = Fraction(11, 10)


def parse_exact(text: str, field: str) -> Fraction:
    """Parse an exact decimal such as ``1.5``; floats never enter."""
    try:
        return Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not an exact number", f"bad_{field}")


@dataclass(frozen=True)
class LabPanel:
    """One intra-protocol laboratory panel, exact where decimal."""

    haemoglobin_g_l: int
    platelets_10e9_l: int
    fibrinogen_g_l: Fraction
    inr: Fraction
    ionised_calcium_mmol_l: Fraction


def _require_fraction_range(value: Fraction, field: str,
                            low: Fraction, high: Fraction) -> None:
    if not isinstance(value, Fraction) or not low <= value <= high:
        reject(f"{field} {value} is outside the recordable range {low}..{high}",
               f"{field}_out_of_range")


def validate_lab_panel(panel: LabPanel) -> LabPanel:
    require_int_range(panel.haemoglobin_g_l, "haemoglobin_g_l", minimum=20, maximum=200)
    require_int_range(panel.platelets_10e9_l, "platelets_10e9_l", minimum=0, maximum=1000)
    _require_fraction_range(panel.fibrinogen_g_l, "fibrinogen_g_l",
                            Fraction(1, 10), Fraction(10))
    _require_fraction_range(panel.inr, "inr", Fraction(1, 2), Fraction(10))
    _require_fraction_range(panel.ionised_calcium_mmol_l, "ionised_calcium_mmol_l",
                            Fraction(3, 10), Fraction(2))
    return panel


@dataclass(frozen=True)
class LabFinding:
    """One target missed and the component or adjunct it calls for."""

    code: str
    action: str


@dataclass(frozen=True)
class LabVerdict:
    compliant: bool
    findings: tuple[LabFinding, ...]


def evaluate_labs(panel: LabPanel) -> LabVerdict:
    """Judge a panel against every target; all misses are reported."""
    checked = validate_lab_panel(panel)
    checks = (
        (checked.haemoglobin_g_l < HB_TARGET_G_L,
         LabFinding("haemoglobin_below_70", "red_cells")),
        (checked.platelets_10e9_l < PLATELET_TARGET_10E9_L,
         LabFinding("platelets_below_50", "platelets")),
        (checked.fibrinogen_g_l < FIBRINOGEN_TARGET_G_L,
         LabFinding("fibrinogen_below_1_5", "fibrinogen")),
        (checked.inr > INR_TARGET, LabFinding("inr_above_1_5", "plasma")),
        (checked.ionised_calcium_mmol_l < IONISED_CALCIUM_TARGET_MMOL_L,
         LabFinding("ionised_calcium_below_1_1", "calcium")),
    )
    findings = tuple(finding for missed, finding in checks if missed)
    return LabVerdict(not findings, findings)


# Deactivation needs the bleeding controlled and physiology recovered:
# systolic pressure back to at least 100, heart rate below 110, shock
# index below 0.9, and, when a panel is supplied, every lab target met.
DEACTIVATION_MIN_SYSTOLIC_BP = 100
DEACTIVATION_MAX_HEART_RATE = 110
DEACTIVATION_MAX_SHOCK_INDEX = Fraction(9, 10)


@dataclass(frozen=True)
class DeactivationVerdict:
    ready: bool
    shock_index: Fraction
    unmet: tuple[str, ...]


def assess_deactivation(*, bleeding_controlled: bool, systolic_bp: int, heart_rate: int,
                        labs: LabPanel | None = None) -> DeactivationVerdict:
    index = shock_index(heart_rate, systolic_bp)
    unmet = [code for holds, code in (
        (not bleeding_controlled, "bleeding_not_controlled"),
        (systolic_bp < DEACTIVATION_MIN_SYSTOLIC_BP, "systolic_bp_below_100"),
        (heart_rate >= DEACTIVATION_MAX_HEART_RATE, "heart_rate_at_or_above_110"),
        (index >= DEACTIVATION_MAX_SHOCK_INDEX, "shock_index_at_or_above_0_9"),
    ) if holds]
    if labs is not None:
        unmet.extend(finding.code for finding in evaluate_labs(labs).findings)
    return DeactivationVerdict(not unmet, index, tuple(unmet))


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
