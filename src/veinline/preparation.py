"""Pure preparation planning: derivation, pooling, splitting, cryo.

Plans are validated here, before any row is written, so the
repository only persists plans that already satisfy volume
conservation and state rules. Volumes are integer millilitres.

Derivation volume conservation is exact arithmetic:

    available  = donation volume + 100 ml additive solution per
                 red-cell yield (the additive is not donor blood)
    unaccounted = available - sum(yield volumes)
    require 0 <= unaccounted <= 75 ml processing-loss allowance

The one exception is an under-volume whole-blood donation, where the
red-cell fraction is discarded by policy: only plasma may be taken,
and the discarded fraction is the unaccounted remainder.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, Units
from veinline.donations import DonationType
from veinline.failures import block, reject

MIN_POOL_PARENTS = 4
MAX_POOL_PARENTS = 6
MAX_POOL_PARENT_VOLUME_ML = 100
MIN_ALIQUOTS = 2
MAX_ALIQUOTS = 4
SPLIT_LOSS_ML = 5
MAX_SPLIT_UNACCOUNTED_ML = 30
CRYO_DEFAULT_VOLUME_ML = 15
CRYO_MIN_VOLUME_ML = 10
CRYO_MAX_VOLUME_ML = 20
CRYO_MIN_PARENT_PLASMA_ML = 200
CRYO_SHELF_LIFE_DAYS = 365

_MIN_ALIQUOT_ML: dict[ComponentType, int] = {
    ComponentType.RED_CELLS: 50,
    ComponentType.PLASMA: 50,
    ComponentType.PLATELETS: 30,
}


@dataclass(frozen=True)
class PoolPlan:
    parent_ids: tuple[str, ...]
    blood_group: BloodGroup
    volume_ml: int
    collected_at: datetime
    expires_at: datetime


def plan_pool(units: Units, at: datetime) -> PoolPlan:
    """Validate pooling buffy-coat platelets into one therapeutic dose.

    Parents must be quarantined (pooling precedes release), share one
    ABO group and one Rh type — Rh-positive material is never pooled
    into an Rh-negative pool, and mixed-Rh pools are refused outright
    so the pool label is never ambiguous — and come from distinct
    donations. Pool expiry is the earliest parent expiry.
    """
    if not MIN_POOL_PARENTS <= len(units) <= MAX_POOL_PARENTS:
        block(
            f"pool needs {MIN_POOL_PARENTS}..{MAX_POOL_PARENTS} parents, got {len(units)}",
            "pool_parent_count",
        )
    ids = [unit.unit_id for unit in units]
    if len(set(ids)) != len(ids):
        block("a unit cannot enter a pool twice", "duplicate_pool_unit")
    for unit in units:
        if unit.component_type is not ComponentType.PLATELETS:
            block(f"unit {unit.unit_id} is not platelets", "pool_not_platelets")
        if unit.status is not ComponentStatus.QUARANTINED:
            block(
                f"{unit.unit_id} is {unit.status.value}, not quarantined",
                "pool_unit_not_quarantined",
            )
        if unit.volume_ml > MAX_POOL_PARENT_VOLUME_ML:
            block(
                f"{unit.unit_id} {unit.volume_ml}ml is not a buffy-coat unit", "pool_unit_too_large"
            )
        unit.ensure_ready_at(at)
    donations = [unit.donation_id for unit in units if unit.donation_id is not None]
    if len(set(donations)) != len(donations):
        block("pool parents must come from distinct donations", "pool_duplicate_donation")
    abo_groups = {unit.blood_group.abo for unit in units}
    if len(abo_groups) != 1:
        block("pool parents must share one ABO group", "pool_abo_mismatch")
    rh_types = {unit.blood_group.rh_positive for unit in units}
    if len(rh_types) != 1:
        block("pool parents must share one Rh type", "pool_rh_mismatch")
    return PoolPlan(
        tuple(ids),
        units[0].blood_group,
        sum(unit.volume_ml for unit in units),
        min(unit.collected_at for unit in units),
        min(unit.expires_at for unit in units),
    )


@dataclass(frozen=True)
class SplitPlan:
    parent_id: str
    volumes_ml: tuple[int, ...]
    status: ComponentStatus


def plan_split(unit: ComponentUnit, volumes_ml: tuple[int, ...], at: datetime) -> SplitPlan:
    """Validate splitting one unit into aliquots that inherit its state.

    Children inherit status (quarantined stays quarantined, available
    stays available), expiry, and processing timestamps. The aliquots
    plus a 5 ml split loss must account for the parent within 30 ml,
    so material cannot silently vanish in a split.
    """
    if unit.component_type not in _MIN_ALIQUOT_ML:
        block(f"{unit.component_type.value} cannot be split", "split_not_supported")
    unit.ensure_live("invalid_component_transition")
    if not MIN_ALIQUOTS <= len(volumes_ml) <= MAX_ALIQUOTS:
        block(
            f"split needs {MIN_ALIQUOTS}..{MAX_ALIQUOTS} aliquots, got {len(volumes_ml)}",
            "split_aliquot_count",
        )
    minimum = _MIN_ALIQUOT_ML[unit.component_type]
    for volume in volumes_ml:
        if volume < minimum:
            block(f"aliquot {volume}ml under {minimum}ml minimum", "aliquot_under_volume")
    unaccounted = unit.volume_ml - sum(volumes_ml)
    if unaccounted < SPLIT_LOSS_ML:
        block("aliquots plus 5ml loss exceed parent", "split_exceeds_parent_volume")
    if unaccounted > MAX_SPLIT_UNACCOUNTED_ML:
        block(f"{unaccounted}ml of parent unaccounted", "split_volume_unaccounted")
    unit.ensure_ready_at(at)
    return SplitPlan(unit.unit_id, volumes_ml, unit.status)


@dataclass(frozen=True)
class CryoprecipitatePlan:
    parent_id: str
    expires_at: datetime


def plan_cryoprecipitate(unit: ComponentUnit, volume_ml: int, at: datetime) -> CryoprecipitatePlan:
    """Validate making cryoprecipitate from one frozen plasma unit.

    The parent plasma is consumed by processing: its status becomes
    ``split`` (no new status value is invented) and the
    ``cryo_from_plasma`` parent relation records why. Child expiry is
    the earlier of the parent expiry and 365 days after manufacture.
    """
    if unit.component_type is not ComponentType.PLASMA:
        block("cryoprecipitate is made from plasma only", "cryo_parent_not_plasma")
    unit.ensure_live("invalid_component_transition")
    if not CRYO_MIN_VOLUME_ML <= volume_ml <= CRYO_MAX_VOLUME_ML:
        block(
            f"cryo {volume_ml}ml outside {CRYO_MIN_VOLUME_ML}..{CRYO_MAX_VOLUME_ML}",
            "cryo_volume_out_of_range",
        )
    if unit.volume_ml < CRYO_MIN_PARENT_PLASMA_ML:
        block(f"plasma {unit.volume_ml}ml too small for cryo", "cryo_parent_too_small")
    if unit.frozen_at is None or unit.thawed_at is not None:
        block("cryoprecipitate needs frozen, unthawed plasma", "cryo_parent_not_frozen")
    if at < unit.frozen_at:
        block("cryo cannot precede plasma freezing", "processing_before_creation")
    unit.ensure_ready_at(at)
    expiry = min(unit.expires_at, at + timedelta(days=CRYO_SHELF_LIFE_DAYS))
    return CryoprecipitatePlan(unit.unit_id, expiry)


ADDITIVE_SOLUTION_ML_PER_RED_CELL_UNIT = 100
MAX_PROCESSING_LOSS_ML = 75
WHOLE_BLOOD_FULL_MIN_ML = 405
MAX_APHERESIS_DOSES = 3
UNDER_VOLUME_RED_FRACTION_ML = 100
DOUBLE_RED_CELL_UNITS = 2

_DONATION_VOLUME_RANGES: dict[DonationType, tuple[int, int]] = {
    DonationType.WHOLE_BLOOD: (300, 550),
    DonationType.PLATELET_APHERESIS: (150, 1200),
    DonationType.PLASMA_APHERESIS: (200, 1200),
    DonationType.DOUBLE_RED_CELLS: (300, 450),
}

# Yield volume windows depend on how the material was collected: a
# buffy-coat platelet dose is far smaller than an apheresis dose.
_YIELD_RANGES: dict[tuple[DonationType, ComponentType], tuple[int, int]] = {
    (DonationType.WHOLE_BLOOD, ComponentType.RED_CELLS): (220, 340),
    (DonationType.WHOLE_BLOOD, ComponentType.PLASMA): (150, 320),
    (DonationType.WHOLE_BLOOD, ComponentType.PLATELETS): (40, 90),
    (DonationType.PLATELET_APHERESIS, ComponentType.PLATELETS): (150, 400),
    (DonationType.PLASMA_APHERESIS, ComponentType.PLASMA): (200, 320),
    (DonationType.DOUBLE_RED_CELLS, ComponentType.RED_CELLS): (220, 340),
}


@dataclass(frozen=True)
class ComponentYield:
    component_type: ComponentType
    volume_ml: int


Yields = tuple[ComponentYield, ...]


@dataclass(frozen=True)
class DerivationPlan:
    donation_type: DonationType
    blood_group: BloodGroup
    donation_volume_ml: int
    yields: Yields
    additive_ml: int
    unaccounted_ml: int

    @property
    def total_yield_ml(self) -> int:
        return sum(item.volume_ml for item in self.yields)


def _check_yield_volumes(donation_type: DonationType, yields: Yields) -> None:
    for item in yields:
        window = _YIELD_RANGES.get((donation_type, item.component_type))
        if window is None:
            block(
                f"{item.component_type.value} not from {donation_type.value}", "yield_not_allowed"
            )
        low, high = window
        if not low <= item.volume_ml <= high:
            block(
                f"{item.component_type.value} {item.volume_ml}ml outside {low}..{high}",
                "yield_volume_out_of_range",
            )


def _check_combination(
    donation_type: DonationType, volume_ml: int, counts: Counter[ComponentType]
) -> None:
    if donation_type is DonationType.WHOLE_BLOOD:
        _check_whole_blood_combination(volume_ml, counts)
    elif donation_type is DonationType.PLATELET_APHERESIS:
        _check_dose_count(counts, ComponentType.PLATELETS, "platelet")
    elif donation_type is DonationType.PLASMA_APHERESIS:
        _check_dose_count(counts, ComponentType.PLASMA, "plasma")
    elif counts != Counter({ComponentType.RED_CELLS: DOUBLE_RED_CELL_UNITS}):
        block("double red cells must yield two units", "missing_required_yield")


def _check_whole_blood_combination(volume_ml: int, counts: Counter[ComponentType]) -> None:
    if volume_ml < WHOLE_BLOOD_FULL_MIN_ML:
        # Under-volume whole blood cannot make a full red-cell or
        # platelet dose; plasma-only recovery is the documented rule.
        if counts != Counter({ComponentType.PLASMA: 1}):
            block(
                f"under {WHOLE_BLOOD_FULL_MIN_ML}ml whole blood yields plasma only",
                "under_volume_donation",
            )
        return
    if counts[ComponentType.RED_CELLS] != 1 or counts[ComponentType.PLASMA] != 1:
        block("whole blood needs one red-cell and one plasma unit", "missing_required_yield")
    if counts[ComponentType.PLATELETS] > 1:
        block("whole blood yields at most one buffy-coat platelet dose", "duplicate_yield_type")


def _check_dose_count(counts: Counter[ComponentType], wanted: ComponentType, label: str) -> None:
    if set(counts) != {wanted} or counts[wanted] > MAX_APHERESIS_DOSES:
        block(
            f"apheresis yields 1..{MAX_APHERESIS_DOSES} {label} doses only",
            "missing_required_yield",
        )


def plan_derivation(
    donation_type: DonationType, volume_ml: int, blood_group: BloodGroup, yields: Yields
) -> DerivationPlan:
    """Validate a derivation; blood group is carried to units unchanged."""
    if not yields:
        reject("a derivation needs at least one yield", "empty_yields")
    low, high = _DONATION_VOLUME_RANGES[donation_type]
    if not low <= volume_ml <= high:
        block(
            f"{donation_type.value} {volume_ml}ml outside {low}..{high}",
            "donation_volume_out_of_range",
        )
    _check_combination(donation_type, volume_ml, Counter(item.component_type for item in yields))
    _check_yield_volumes(donation_type, yields)
    red_units = sum(1 for item in yields if item.component_type is ComponentType.RED_CELLS)
    additive = ADDITIVE_SOLUTION_ML_PER_RED_CELL_UNIT * red_units
    unaccounted = volume_ml + additive - sum(item.volume_ml for item in yields)
    if unaccounted < 0:
        block("yields exceed donation plus additive", "yield_exceeds_donation_volume")
    under_volume = donation_type is DonationType.WHOLE_BLOOD and volume_ml < WHOLE_BLOOD_FULL_MIN_ML
    if not under_volume and unaccounted > MAX_PROCESSING_LOSS_ML:
        block(
            f"{unaccounted}ml unaccounted, over {MAX_PROCESSING_LOSS_ML}ml loss",
            "processing_loss_too_high",
        )
    if under_volume and yields[0].volume_ml > volume_ml - UNDER_VOLUME_RED_FRACTION_ML:
        # At least 100 ml of the bag is red-cell fraction and line
        # loss; claiming more plasma than that is not credible.
        block("plasma yield crowds out the red-cell fraction", "yield_exceeds_donation_volume")
    return DerivationPlan(donation_type, blood_group, volume_ml, yields, additive, unaccounted)
