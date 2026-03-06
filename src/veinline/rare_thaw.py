"""Thaw/wash quality checks for frozen rare units.

Deglycerolisation is judged on exact recovery, haemolysis,
haematocrit, and residual glycerol against stated limits; the
stored verdict is recomputed on validation so a hand-written row
cannot release a unit the assessment failed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.rare_frozen import WashMethod
from veinline.rare_phenotypes import cleaned_rare_record
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import require_exact_in_band, require_identifier, require_int_range

# Thaw/wash release limits. Recovery is recovered red-cell volume
# over pre-freeze red-cell volume, exact: 182 of 210 mL is 260/3 %,
# and a float rounding that to 86.7 must never flip the 80% floor.
RECOVERY_FLOOR_PCT = Fraction(80)
HAEMOLYSIS_CEILING_PCT = Fraction(1)
HAEMATOCRIT_BAND_PCT = (Fraction(35), Fraction(65))
RESIDUAL_GLYCEROL_CEILING_PCT = Fraction(1)
PCT_BAND = (Fraction(0), Fraction(100))


@dataclass(frozen=True)
class ThawWashAssessment(Reasoned):
    """Quality verdict for one thaw/wash, with exact recovery."""

    recovery_pct: Fraction  # exact recovered share
    passed: bool  # every limit met
    expires_at: datetime


def assess_thaw_wash(*, wash_method: WashMethod, thawed_at: datetime,
                     pre_freeze_rbc_ml: int, recovered_rbc_ml: int,
                     haematocrit_pct: Fraction, haemolysis_pct: Fraction,
                     residual_glycerol_pct: Fraction) -> ThawWashAssessment:
    """Judge a deglycerolised unit; every limit is checked, none clamped.

    Recovering more red cells than were frozen is unusable input
    (a swapped volume), refused outright rather than passed at
    over 100%. Haemolysis must be strictly below 1%: exactly on
    the ceiling fails, as the ceiling is the limit itself.
    """
    require_aware(thawed_at)
    require_int_range(pre_freeze_rbc_ml, "pre_freeze_rbc_ml",
                      minimum=50, maximum=500)
    require_int_range(recovered_rbc_ml, "recovered_rbc_ml",
                      minimum=0, maximum=500)
    if recovered_rbc_ml > pre_freeze_rbc_ml:
        reject(f"recovered {recovered_rbc_ml} mL exceeds pre-freeze "
               f"{pre_freeze_rbc_ml} mL", "recovery_over_100")
    for value, field in ((haematocrit_pct, "haematocrit_pct"),
                         (haemolysis_pct, "haemolysis_pct"),
                         (residual_glycerol_pct, "residual_glycerol_pct")):
        require_exact_in_band(value, field, PCT_BAND)
    recovery = Fraction(recovered_rbc_ml, pre_freeze_rbc_ml) * 100
    reasons: list[str] = []
    if recovery < RECOVERY_FLOOR_PCT:
        reasons.append("recovery_below_80")
    if haemolysis_pct >= HAEMOLYSIS_CEILING_PCT:
        reasons.append("haemolysis_at_or_above_1")
    if not HAEMATOCRIT_BAND_PCT[0] <= haematocrit_pct <= HAEMATOCRIT_BAND_PCT[1]:
        reasons.append("haematocrit_outside_35_65")
    if residual_glycerol_pct > RESIDUAL_GLYCEROL_CEILING_PCT:
        reasons.append("residual_glycerol_above_1")
    return ThawWashAssessment(
        recovery_pct=recovery, passed=not reasons, reason_codes=tuple(reasons),
        expires_at=thawed_at + timedelta(hours=wash_method.post_thaw_hours))


@dataclass(frozen=True)
class ThawWashCheck(Reasoned, Noted):
    """One recorded thaw/wash quality check for a frozen unit."""

    check_id: str
    frozen_unit_id: str  # unit quality-checked
    checked_at: datetime
    wash_method: WashMethod
    pre_freeze_rbc_ml: int
    recovered_rbc_ml: int
    recovery_pct: Fraction  # stored exact recovery
    haematocrit_pct: Fraction
    haemolysis_pct: Fraction
    residual_glycerol_pct: Fraction
    passed: bool  # stored verdict, recomputed on validate
    expires_at: datetime
    actor: str


def _assess_check(check: ThawWashCheck) -> ThawWashAssessment:
    """Re-judge a check from its measured inputs, one spelling."""
    return assess_thaw_wash(
        wash_method=check.wash_method, thawed_at=check.checked_at,
        pre_freeze_rbc_ml=check.pre_freeze_rbc_ml,
        recovered_rbc_ml=check.recovered_rbc_ml,
        haematocrit_pct=check.haematocrit_pct,
        haemolysis_pct=check.haemolysis_pct,
        residual_glycerol_pct=check.residual_glycerol_pct)


def validate_thaw_check(check: ThawWashCheck) -> ThawWashCheck:
    """Normalise a check, refusing a verdict its numbers do not earn.

    The stored recovery, pass flag, reasons, and expiry are
    recomputed from the measured inputs, so a hand-written row or
    a caller bug cannot release a unit the assessment failed.
    """
    assessed = _assess_check(check)
    stored = (check.recovery_pct, check.passed, check.reason_codes, check.expires_at)
    earned = (assessed.recovery_pct, assessed.passed, assessed.reason_codes,
              assessed.expires_at)
    if stored != earned:
        reject("thaw check verdict does not match its measured inputs",
               "thaw_check_verdict_mismatch")
    return cleaned_rare_record(check, check_id=require_identifier,
                               frozen_unit_id=require_identifier)


def build_thaw_check(check_id: str, frozen_unit_id: str, *, wash_method: WashMethod,
                     thawed_at: datetime, pre_freeze_rbc_ml: int,
                     recovered_rbc_ml: int, haematocrit_pct: Fraction,
                     haemolysis_pct: Fraction, residual_glycerol_pct: Fraction,
                     actor: str, notes: str = "") -> ThawWashCheck:
    """Assess and package one thaw/wash check in a single step."""
    assessed = assess_thaw_wash(
        wash_method=wash_method, thawed_at=thawed_at, pre_freeze_rbc_ml=pre_freeze_rbc_ml,
        recovered_rbc_ml=recovered_rbc_ml, haematocrit_pct=haematocrit_pct,
        haemolysis_pct=haemolysis_pct, residual_glycerol_pct=residual_glycerol_pct)
    return validate_thaw_check(ThawWashCheck(
        check_id=check_id, frozen_unit_id=frozen_unit_id, checked_at=thawed_at,
        wash_method=wash_method, pre_freeze_rbc_ml=pre_freeze_rbc_ml,
        recovered_rbc_ml=recovered_rbc_ml, recovery_pct=assessed.recovery_pct,
        haematocrit_pct=haematocrit_pct, haemolysis_pct=haemolysis_pct,
        residual_glycerol_pct=residual_glycerol_pct, passed=assessed.passed,
        reason_codes=assessed.reason_codes, expires_at=assessed.expires_at,
        actor=actor, notes=notes))
