"""Fractionation domain: classification, freeze grade, hold, pools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import refused
from veinline import fractionation as frac
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit
from veinline.donations import DonationType
from veinline.testing import TestCode

COLLECTED = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)


def test_classification_is_exact_by_collection() -> None:
    assert frac.classify(DonationType.WHOLE_BLOOD) is frac.PlasmaClass.RECOVERED
    assert frac.classify(DonationType.PLASMA_APHERESIS) is frac.PlasmaClass.SOURCE
    for other in (DonationType.PLATELET_APHERESIS, DonationType.DOUBLE_RED_CELLS):
        refused("plasma_class_undefined", lambda other=other: frac.classify(other))


def test_freeze_grade_boundaries_are_inclusive() -> None:
    grade = frac.freeze_grade
    assert grade(COLLECTED, None) is None
    assert grade(COLLECTED, COLLECTED) is frac.FreezeGrade.FRESH_FROZEN
    assert grade(COLLECTED, COLLECTED + timedelta(hours=24)) is frac.FreezeGrade.FRESH_FROZEN
    just_late = COLLECTED + timedelta(hours=24, seconds=1)
    assert grade(COLLECTED, just_late) is frac.FreezeGrade.FROZEN
    assert grade(COLLECTED, COLLECTED + timedelta(hours=72)) is frac.FreezeGrade.FROZEN
    assert grade(COLLECTED, COLLECTED + timedelta(hours=72, seconds=1)) is None
    refused("frozen_before_collection",
            lambda: grade(COLLECTED, COLLECTED - timedelta(seconds=1)))


def test_viral_markers_are_the_infectious_panel() -> None:
    assert frac.VIRAL_MARKERS == (
        TestCode.HIV_ANTIGEN_ANTIBODY, TestCode.HBV_SURFACE_ANTIGEN, TestCode.HBV_NAT,
        TestCode.HCV_ANTIBODY, TestCode.HCV_NAT, TestCode.HIV_NAT, TestCode.SYPHILIS)


def test_inventory_hold_is_sixty_days_from_collection() -> None:
    ends = COLLECTED + timedelta(days=60)
    assert frac.hold_until(COLLECTED) == ends
    assert frac.on_hold(COLLECTED, ends - timedelta(seconds=1))
    assert not frac.on_hold(COLLECTED, ends)


def make_unit(unit_id: str = "PLS-1", donation_id: str = "DON-1", *,
              volume_ml: int = 220, collected_at: datetime = COLLECTED,
              status: ComponentStatus = ComponentStatus.QUARANTINED,
              component_type: ComponentType = ComponentType.PLASMA,
              frozen_at: datetime | None = None,
              thawed_at: datetime | None = None) -> ComponentUnit:
    frozen = COLLECTED + timedelta(hours=6) if frozen_at is None else frozen_at
    return ComponentUnit(
        unit_id=unit_id, donation_id=donation_id, parent_unit_id=None,
        component_type=component_type, blood_group=BloodGroup.O_NEG, status=status,
        volume_ml=volume_ml, collected_at=collected_at,
        expires_at=collected_at + timedelta(days=365),
        created_at=collected_at + timedelta(hours=2),
        frozen_at=frozen, thawed_at=thawed_at)


def candidate(unit: ComponentUnit, *, markers: bool = True,
              plasma_class: frac.PlasmaClass = frac.PlasmaClass.RECOVERED,
              ) -> frac.PoolCandidate:
    return frac.PoolCandidate(unit, plasma_class, markers)


AT = COLLECTED + timedelta(days=10)


def test_pool_assessment_exact_volume_shortfall_and_hold() -> None:
    younger = make_unit("PLS-2", "DON-2", volume_ml=250,
                        collected_at=COLLECTED + timedelta(days=5),
                        frozen_at=COLLECTED + timedelta(days=5, hours=30))
    pool = frac.assess_pool((candidate(make_unit()), candidate(younger)), 500, AT)
    assert pool.eligible and pool.plasma_class is frac.PlasmaClass.RECOVERED
    assert (pool.total_volume_ml, pool.shortfall_ml, pool.surplus_ml) == (470, 30, 0)
    assert pool.fill_fraction == Fraction(47, 50) and not pool.meets_target
    # Hold runs from the youngest collection, not the oldest.
    assert pool.hold_until == COLLECTED + timedelta(days=65)
    assert pool.held_at(pool.hold_until - timedelta(seconds=1))
    assert not pool.held_at(pool.hold_until)
    assert [verdict.grade for verdict in pool.verdicts] == [
        frac.FreezeGrade.FRESH_FROZEN, frac.FreezeGrade.FROZEN]
    over = frac.assess_pool((candidate(make_unit()), candidate(younger)), 470, AT)
    assert over.meets_target and over.fill_fraction == 1 and over.surplus_ml == 0
    surplus = frac.assess_pool((candidate(make_unit()), candidate(younger)), 400, AT)
    assert surplus.surplus_ml == 70 and surplus.fill_fraction == Fraction(47, 40)


def test_pool_recording_errors_raise() -> None:
    unit = candidate(make_unit())
    refused("pool_empty", lambda: frac.assess_pool((), 500, AT))
    refused("duplicate_pool_unit", lambda: frac.assess_pool((unit, unit), 500, AT))
    sibling = candidate(make_unit("PLS-9", "DON-1"))
    refused("duplicate_pool_donation",
            lambda: frac.assess_pool((unit, sibling), 500, AT))
    source = candidate(make_unit("PLS-3", "DON-3"),
                       plasma_class=frac.PlasmaClass.SOURCE)
    refused("mixed_plasma_class", lambda: frac.assess_pool((unit, source), 500, AT))
    refused("target_volume_ml_out_of_range", lambda: frac.assess_pool((unit,), 0, AT))


def test_candidate_refusal_reasons_are_itemised() -> None:
    cases = [
        (make_unit(component_type=ComponentType.RED_CELLS), True, ("not_plasma",)),
        (make_unit(status=ComponentStatus.AVAILABLE), True, ("unit_available",)),
        (make_unit(), False, ("viral_markers_not_negative",)),
    ]
    for unit, markers, reasons in cases:
        verdict = frac.assess_pool((candidate(unit, markers=markers),), 500, AT).verdicts[0]
        assert verdict.reason_codes == reasons and not verdict.eligible
    expired = frac.assess_pool((candidate(make_unit()),), 500,
                               COLLECTED + timedelta(days=365)).verdicts[0]
    assert expired.reason_codes == ("unit_expired",)
    unfrozen = make_unit(frozen_at=COLLECTED)
    object.__setattr__(unfrozen, "frozen_at", None)
    verdict = frac.assess_pool((candidate(unfrozen),), 500, AT).verdicts[0]
    assert verdict.reason_codes == ("unit_not_frozen",) and verdict.grade is None
    late = make_unit(frozen_at=COLLECTED + timedelta(hours=73))
    verdict = frac.assess_pool((candidate(late),), 500, AT).verdicts[0]
    assert verdict.reason_codes == ("freeze_window_missed",)
    thawed = make_unit(thawed_at=COLLECTED + timedelta(days=2))
    verdict = frac.assess_pool((candidate(thawed),), 500, AT).verdicts[0]
    assert verdict.reason_codes == ("unit_thawed",)


def test_yield_recovery_is_exact_with_inclusive_band() -> None:
    albumin = frac.ProductKind.ALBUMIN
    exact = frac.assess_yield(albumin, 440, Fraction("8.8"))
    assert exact.expected == 11 and exact.recovery == Fraction(4, 5)
    assert exact.variance == Fraction(-11, 5) and exact.in_band
    assert frac.assess_yield(albumin, 440, Fraction("13.2")).recovery == Fraction(6, 5)
    assert frac.assess_yield(albumin, 440, Fraction("13.2")).in_band
    assert frac.assess_yield(albumin, 440, Fraction("8.7")).standing is frac.YieldStanding.LOW
    high = frac.assess_yield(albumin, 440, Fraction("13.3"))
    assert high.standing is frac.YieldStanding.HIGH and not high.in_band
    ivig = frac.assess_yield(frac.ProductKind.IMMUNOGLOBULIN, 2000, Fraction(9))
    assert ivig.expected == 9 and ivig.recovery == 1
    fviii = frac.assess_yield(frac.ProductKind.FACTOR_VIII, 500, Fraction(100))
    assert fviii.expected == 100 and frac.ProductKind.FACTOR_VIII.unit_label == "IU"
    refused("negative_yield", lambda: frac.assess_yield(albumin, 440, Fraction(-1)))
    refused("pool_volume_ml_out_of_range",
            lambda: frac.assess_yield(albumin, 0, Fraction(1)))


def test_shipment_temperature_boundary() -> None:
    assert frac.shipment_temperature_ok(Fraction(-20))
    assert frac.shipment_temperature_ok(Fraction("-25.5"))
    assert not frac.shipment_temperature_ok(Fraction("-19.9"))


def test_lookback_exposure_splits_implicated_and_exposed() -> None:
    members = tuple(
        frac.PoolMember("POOL-1", f"PLS-{n}", f"DON-{n}", f"D-{n}", volume,
                        frac.FreezeGrade.FRESH_FROZEN)
        for n, volume in ((1, 220), (2, 250), (3, 230)))
    exposure = frac.lookback_exposure(members, frozenset({"DON-2"}))
    assert exposure.affected
    assert [m.unit_id for m in exposure.implicated] == ["PLS-2"]
    assert [m.unit_id for m in exposure.exposed] == ["PLS-1", "PLS-3"]
    assert exposure.implicated_volume_ml == 250 and exposure.total_volume_ml == 700
    assert exposure.exposure_fraction == Fraction(5, 14)
    clean = frac.lookback_exposure(members, frozenset({"DON-99"}))
    assert not clean.affected and clean.exposure_fraction == 0
    assert frac.lookback_exposure((), frozenset()).exposure_fraction == 0
