"""Fractionation yield, shipment, and lookback records.

Plasma classification and pool assessment live in
veinline.fractionation_pool and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.fractionation_pool import (
    FRACTIONATION_FREEZE_WINDOW,
    FRESH_FROZEN_WINDOW,
    INVENTORY_HOLD,
    MAX_TARGET_VOLUME_ML,
    RECOVERY_HIGH,
    RECOVERY_LOW,
    VIRAL_MARKERS,
    CandidateVerdict,
    FreezeGrade,
    PlasmaClass,
    PoolAssessment,
    PoolCandidate,
    _PoolShape,
    _UnitRef,
    assess_pool,
    classify,
    freeze_grade,
    hold_until,
    on_hold,
)
from veinline.records import Noted
from veinline.validation import ParseableEnum, require_int_range

__all__ = [
    "FRACTIONATION_FREEZE_WINDOW",
    "FRESH_FROZEN_WINDOW",
    "INVENTORY_HOLD",
    "MAX_TARGET_VOLUME_ML",
    "RECOVERY_HIGH",
    "RECOVERY_LOW",
    "SHIPMENT_MAX_CELSIUS",
    "VIRAL_MARKERS",
    "CandidateVerdict",
    "FractionationPool",
    "FractionationShipment",
    "FreezeGrade",
    "LookbackCase",
    "LookbackExposure",
    "PlasmaClass",
    "PoolAssessment",
    "PoolCandidate",
    "PoolMember",
    "PoolStatus",
    "ProductKind",
    "YieldAssessment",
    "YieldRecord",
    "YieldStanding",
    "assess_pool",
    "assess_yield",
    "classify",
    "freeze_grade",
    "hold_until",
    "lookback_exposure",
    "on_hold",
    "shipment_temperature_ok",
]

# A shipment travels frozen: at or below -20 C, boundary inclusive.
SHIPMENT_MAX_CELSIUS = Fraction(-20)

class ProductKind(ParseableEnum):
    ALBUMIN = "albumin"
    IMMUNOGLOBULIN = "immunoglobulin"
    FACTOR_VIII = "factor_viii"
    FIBRINOGEN = "fibrinogen"

    @property
    def unit_label(self) -> str:
        return _PRODUCT_UNITS[self]

    @property
    def expected_per_litre(self) -> Fraction:
        """Policy yield rate: product units per litre of plasma."""
        return _EXPECTED_PER_LITRE[self]


_PRODUCT_UNITS = { ProductKind.ALBUMIN: "g", ProductKind.IMMUNOGLOBULIN: "g",
    ProductKind.FACTOR_VIII: "IU", ProductKind.FIBRINOGEN: "g",
}
_EXPECTED_PER_LITRE = {
    ProductKind.ALBUMIN: Fraction(25), ProductKind.IMMUNOGLOBULIN: Fraction(9, 2),
    ProductKind.FACTOR_VIII: Fraction(200), ProductKind.FIBRINOGEN: Fraction(2),
}


class YieldStanding(ParseableEnum):
    LOW = "low"
    IN_BAND = "in_band"
    HIGH = "high"


@dataclass(frozen=True, kw_only=True)
class _VolumeMl:
    volume_ml: int


@dataclass(frozen=True, kw_only=True)
class _YieldShape:
    """Product, expected/actual/recovery, and standing of a yield."""

    product: ProductKind
    expected: Fraction
    actual: Fraction
    recovery: Fraction
    standing: YieldStanding


@dataclass(frozen=True)
class YieldAssessment(_YieldShape, _VolumeMl):
    """One product's yield from one pool, judged exactly."""

    variance: Fraction

    @property
    def in_band(self) -> bool:
        return self.standing is YieldStanding.IN_BAND


def assess_yield(product: ProductKind, pool_volume_ml: int, actual: Fraction) -> YieldAssessment:
    """Judge an actual yield against the exact expected yield.

    Expected is the per-litre rate times the pool's exact litres, so
    a 440 ml pool expects exactly 11 g of albumin. A negative actual
    or a non-positive pool volume is a recording error, never clamped
    to zero. Recovery and variance keep full precision: 8.8 g from
    that pool is recovery exactly 4/5, in band.
    """
    require_int_range(pool_volume_ml, "pool_volume_ml", minimum=1, maximum=MAX_TARGET_VOLUME_ML)
    if actual < 0:
        reject("actual yield cannot be negative", "negative_yield")
    expected = product.expected_per_litre * Fraction(pool_volume_ml, 1000)
    recovery = actual / expected
    standing = (YieldStanding.LOW if recovery < RECOVERY_LOW else
                YieldStanding.HIGH if recovery > RECOVERY_HIGH else
                YieldStanding.IN_BAND)
    return YieldAssessment(actual - expected, product=product, expected=expected,
                           actual=actual, recovery=recovery, standing=standing,
                           volume_ml=pool_volume_ml)


def shipment_temperature_ok(celsius: Fraction) -> bool:
    """Frozen shipment: at or below -20 C, boundary inclusive."""
    return celsius <= SHIPMENT_MAX_CELSIUS


# --- Lookback on a reactive pool ---------------------------------------
#
# When a donor later tests reactive, every pool their plasma joined is
# implicated: the reactive member is identified, and every other
# member was exposed to the same manufactured batch, so the whole
# pool -- not just one unit -- is recalled or quarantined. The
# exposure fraction says how much of the pool's volume the reactive
# donations contributed, exactly.


@dataclass(frozen=True, kw_only=True)
class _Pooled:
    """The pool a stored fractionation record belongs to."""

    pool_id: str


@dataclass(frozen=True, kw_only=True)
class _Acted:
    """Operator who recorded a stored fractionation record."""

    actor: str


@dataclass(frozen=True, kw_only=True)
class _DonorRef:
    donation_id: str
    donor_id: str


@dataclass(frozen=True, kw_only=True)
class _ExposureShape:
    implicated_volume_ml: int
    exposure_fraction: Fraction


@dataclass(frozen=True)
class PoolMember(_UnitRef, _Pooled, _DonorRef, _VolumeMl):
    """One unit's membership of one pool, snapshotting its facts."""

    grade: FreezeGrade


@dataclass(frozen=True)
class LookbackExposure(_ExposureShape, _VolumeMl):
    """A pool's exposure to reactive donations, by member and volume."""

    implicated: tuple[PoolMember, ...]
    exposed: tuple[PoolMember, ...]

    @property
    def affected(self) -> bool:
        return bool(self.implicated)


def lookback_exposure(members: tuple[PoolMember, ...],
                      reactive_donation_ids: frozenset[str]) -> LookbackExposure:
    """Split a pool's members into implicated and exposed, exactly."""
    implicated = tuple(member for member in members if member.donation_id in reactive_donation_ids)
    exposed = tuple(member for member in members if member.donation_id not in reactive_donation_ids)
    total = sum(member.volume_ml for member in members)
    implicated_volume = sum(member.volume_ml for member in implicated)
    fraction = Fraction(implicated_volume, total) if total else Fraction(0)
    return LookbackExposure(implicated, exposed, volume_ml=total,
                            implicated_volume_ml=implicated_volume,
                            exposure_fraction=fraction)


# --- Stored records -----------------------------------------------------


class PoolStatus(ParseableEnum):
    ASSEMBLED = "assembled"
    SHIPPED = "shipped"
    QUARANTINED = "quarantined"
    RECALLED = "recalled"


@dataclass(frozen=True)
class FractionationPool(_Pooled, _PoolShape, _Acted, Noted):
    """One assembled pool: class, exact volumes, hold, and standing."""

    status: PoolStatus
    unit_count: int
    assembled_at: datetime


@dataclass(frozen=True)
class FractionationShipment(_Pooled, _VolumeMl, _Acted, Noted):
    """One pool shipped to one fractionator, frozen, after its hold."""

    shipment_id: str
    fractionator: str
    shipped_at: datetime
    celsius: Fraction


@dataclass(frozen=True)
class YieldRecord(_Pooled, _YieldShape, _Acted, Noted):
    """One product yield reported for one pool, with its judgement."""

    yield_id: str
    recorded_at: datetime


@dataclass(frozen=True)
class LookbackCase(_Pooled, _DonorRef, _ExposureShape, _Acted, Noted):
    """One reactive donation's implication of one pool."""

    case_id: str
    pool_status: PoolStatus
    opened_at: datetime
