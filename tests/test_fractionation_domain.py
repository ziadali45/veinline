"""Fractionation domain: classification, freeze grade, hold, pools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import refused
from veinline import fractionation as frac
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
