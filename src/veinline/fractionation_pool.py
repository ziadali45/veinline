"""Fractionation plasma class, freeze grade, and pool assessment.

Split from veinline.fractionation, which keeps yield, shipment,
and lookback records and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.components import ComponentStatus, ComponentUnit
from veinline.donations import DonationType
from veinline.failures import reject
from veinline.records import Reasoned
from veinline.testing import TestCategory, TestCode
from veinline.timeutil import require_all_aware, require_aware
from veinline.validation import ParseableEnum, require_int_range

# Policy windows, in one place so a revision is one reviewable change.
FRESH_FROZEN_WINDOW = timedelta(hours=24)


FRACTIONATION_FREEZE_WINDOW = timedelta(hours=72)


INVENTORY_HOLD = timedelta(days=60)


MAX_TARGET_VOLUME_ML = 10_000_000


class PlasmaClass(ParseableEnum):
    RECOVERED = "recovered"
    SOURCE = "source"


_CLASS_BY_DONATION = {
    DonationType.WHOLE_BLOOD: PlasmaClass.RECOVERED,
    DonationType.PLASMA_APHERESIS: PlasmaClass.SOURCE,
}


def classify(donation_type: DonationType) -> PlasmaClass:
    """Recovered vs source plasma, exactly by how it was collected.

    Plasma separated from a whole-blood donation is recovered plasma;
    plasma collected by apheresis is source plasma. A platelet
    apheresis or double-red-cell donation yields no fractionation
    plasma in this service, so classifying one is refused rather than
    guessed into a class its labelling cannot support.
    """
    plasma_class = _CLASS_BY_DONATION.get(donation_type)
    if plasma_class is None:
        reject(f"{donation_type.value} yields no fractionation plasma", "plasma_class_undefined")
    return plasma_class


class FreezeGrade(ParseableEnum):
    FRESH_FROZEN = "fresh_frozen"
    FROZEN = "frozen"


def freeze_grade(collected_at: datetime, frozen_at: datetime | None) -> FreezeGrade | None:
    """Grade by time to freeze; ``None`` when not frozen in time.

    Frozen within 24 hours of collection (inclusive) is fresh-frozen;
    within 72 hours (inclusive) it is accepted for fractionation as
    plain frozen plasma, whose labile factors have partly decayed.
    Later than that, or never frozen, the unit is not fractionation
    plasma at all. A freeze stamp before collection is a recording
    error and raises instead of grading nonsense.
    """
    if frozen_at is None:
        require_aware(collected_at)
        return None
    require_all_aware(collected_at, frozen_at)
    if frozen_at < collected_at:
        reject("plasma cannot freeze before collection", "frozen_before_collection")
    elapsed = frozen_at - collected_at
    if elapsed <= FRESH_FROZEN_WINDOW:
        return FreezeGrade.FRESH_FROZEN
    return FreezeGrade.FROZEN if elapsed <= FRACTIONATION_FREEZE_WINDOW else None


# The viral markers a fractionation donation must clear: every
# infectious test in the panel. Grouping and the antibody screen speak
# to transfusion compatibility, not to the safety of a manufactured
# product, so they do not gate a pool; malaria antibody is optional in
# the panel and gates only when it was performed (the store checks it).
VIRAL_MARKERS: tuple[TestCode, ...] = tuple(code for code in TestCode
    if code.category is TestCategory.INFECTIOUS and code is not TestCode.MALARIA_ANTIBODY)


def hold_until(collected_at: datetime) -> datetime:
    """When one collection's inventory hold ends: collection + 60 days."""
    return require_aware(collected_at) + INVENTORY_HOLD


def on_hold(collected_at: datetime, at: datetime) -> bool:
    """True while ``at`` is before the hold ends; the end instant ships."""
    return require_aware(at) < hold_until(collected_at)


@dataclass(frozen=True, kw_only=True)
class _PoolShape:
    """Class, exact target/total volumes, and hold end of a pool."""

    plasma_class: PlasmaClass
    target_volume_ml: int
    total_volume_ml: int
    hold_until: datetime


@dataclass(frozen=True)
class _UnitRef:
    unit_id: str


@dataclass(frozen=True)
class PoolCandidate:
    """One plasma unit offered to a pool, with its marker verdict.

    ``markers_negative`` is the store's reading of the donation's
    panel (every viral marker confirmed negative); the domain judges
    the unit's own facts and takes that verdict as given, so the
    panel algorithm stays owned by the testing area.
    """

    unit: ComponentUnit
    donation_type: DonationType
    markers_negative: bool

    @property
    def plasma_class(self) -> PlasmaClass:
        return classify(self.donation_type)

    @property
    def grade(self) -> FreezeGrade | None:
        return freeze_grade(self.unit.collected_at, self.unit.frozen_at)

    def refusal_reasons(self, at: datetime) -> tuple[str, ...]:
        """Every reason this unit cannot join a pool assembled at ``at``."""
        unit = self.unit
        freeze = ("unit_thawed" if unit.thawed_at is not None else
                  "unit_not_frozen" if unit.frozen_at is None else
                  "freeze_window_missed" if self.grade is None else "")
        checks = (
            (unit.component_type is not ComponentType.PLASMA, "not_plasma"),
            (unit.status is not ComponentStatus.QUARANTINED,
             f"unit_{unit.status.value}"),
            (at >= unit.expires_at, "unit_expired"),
            (bool(freeze), freeze),
            (not self.markers_negative, "viral_markers_not_negative"),
        )
        return tuple(code for failed, code in checks if failed)


@dataclass(frozen=True)
class CandidateVerdict(_UnitRef, Reasoned):
    """One candidate's eligibility, with its grade when it has one."""

    grade: FreezeGrade | None

    @property
    def eligible(self) -> bool:
        return self.fits


@dataclass(frozen=True)
class PoolAssessment(_PoolShape):
    """A proposed pool judged exactly: volume, fill, hold, verdicts."""

    shortfall_ml: int
    surplus_ml: int
    fill_fraction: Fraction
    verdicts: tuple[CandidateVerdict, ...]

    @property
    def meets_target(self) -> bool:
        return self.shortfall_ml == 0

    @property
    def all_eligible(self) -> bool:
        return all(verdict.eligible for verdict in self.verdicts)

    def held_at(self, at: datetime) -> bool:
        return require_aware(at) < self.hold_until


def assess_pool(candidates: tuple[PoolCandidate, ...], target_volume_ml: int,
                at: datetime) -> PoolAssessment:
    """Judge a proposed pool: one class, exact volume, youngest hold.

    An empty pool, a duplicated unit or donation, and a mixed-class
    pool are recording errors and raise: none of them is a pool that
    can be filed and fixed later. Ineligible units do not raise; each
    carries its refusal reasons so the operator sees every problem at
    once. The pool's hold runs from its youngest collection, because
    that donor has had the least time to seroconvert and return.
    """
    require_aware(at)
    require_int_range(target_volume_ml, "target_volume_ml", minimum=1, maximum=MAX_TARGET_VOLUME_ML)
    if not candidates:
        reject("a fractionation pool needs at least one unit", "pool_empty")
    unit_ids = [candidate.unit.unit_id for candidate in candidates]
    if len(set(unit_ids)) != len(unit_ids):
        reject("a unit is offered to the pool twice", "duplicate_pool_unit")
    donation_ids = [candidate.unit.donation_id for candidate in candidates]
    if len(set(donation_ids)) != len(donation_ids):
        reject("two units from one donation cannot join one pool", "duplicate_pool_donation")
    classes = {candidate.plasma_class for candidate in candidates}
    if len(classes) != 1:
        reject("recovered and source plasma are never pooled together", "mixed_plasma_class")
    total = sum(candidate.unit.volume_ml for candidate in candidates)
    verdicts = tuple(CandidateVerdict(candidate.unit.unit_id, candidate.grade,
                                      reason_codes=candidate.refusal_reasons(at))
                     for candidate in candidates)
    return PoolAssessment(plasma_class=candidates[0].plasma_class,
        target_volume_ml=target_volume_ml,
        total_volume_ml=total, shortfall_ml=max(target_volume_ml - total, 0),
        surplus_ml=max(total - target_volume_ml, 0),
        fill_fraction=Fraction(total, target_volume_ml),
        hold_until=max(hold_until(candidate.unit.collected_at) for candidate in candidates),
        verdicts=verdicts)


# --- Yield tracking ----------------------------------------------------
#
# A fractionator reports what a pool yielded per product. Expected
# yield is a policy rate per litre of plasma, exact; recovery is the
# actual over the expected, judged against a four-fifths to
# six-fifths band. Below the band the pool under-performed (poor
# plasma quality, process loss, or a reporting slip); above it is
# just as suspect, because product cannot come from plasma that was
# not there. Boundaries are inclusive: exactly 4/5 is in band.
RECOVERY_LOW = Fraction(4, 5)
RECOVERY_HIGH = Fraction(6, 5)


