"""Donor records and eligibility evaluation.

Eligibility is a pure function of donor facts, service policy, and the
assessment date, so the same inputs always produce the same answer and
every refusal carries a stable reason code plus, where time alone can
change the answer, the earliest date to reassess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum

from veinline.blood import BloodGroup
from veinline.errors import ValidationError

MIN_RECORDABLE_WEIGHT_KG = 20.0
MAX_RECORDABLE_WEIGHT_KG = 400.0


class Sex(Enum):
    FEMALE = "female"
    MALE = "male"
    UNSPECIFIED = "unspecified"

    @classmethod
    def parse(cls, text: str) -> Sex:
        normalised = text.strip().lower()
        for sex in cls:
            if sex.value == normalised:
                return sex
        valid = ", ".join(sex.value for sex in cls)
        raise ValidationError(f"unknown sex {text!r}; expected one of {valid}", code="unknown_sex")


@dataclass(frozen=True)
class Donor:
    donor_id: str
    full_name: str
    blood_group: BloodGroup
    date_of_birth: date
    sex: Sex = Sex.UNSPECIFIED
    weight_kg: float | None = None
    contact: str = ""
    deferred_until: date | None = None
    deferral_reason: str = ""
    permanently_deferred: bool = False

    def age_on(self, day: date) -> int:
        years = day.year - self.date_of_birth.year
        if (day.month, day.day) < (self.date_of_birth.month, self.date_of_birth.day):
            years -= 1
        return years


def validate_donor(donor: Donor, *, today: date) -> None:
    if not donor.donor_id.strip():
        raise ValidationError("donor id must not be blank", code="blank_donor_id")
    if not donor.full_name.strip():
        raise ValidationError("donor name must not be blank", code="blank_donor_name")
    if donor.date_of_birth > today:
        raise ValidationError("date of birth is in the future", code="future_date_of_birth")
    if (
        donor.weight_kg is not None
        and not MIN_RECORDABLE_WEIGHT_KG <= donor.weight_kg <= MAX_RECORDABLE_WEIGHT_KG
    ):
        raise ValidationError(
            f"weight {donor.weight_kg} kg is outside the recordable range",
            code="implausible_weight",
        )
    if donor.deferred_until is not None and not donor.deferral_reason.strip():
        raise ValidationError(
            "a deferral date requires a recorded reason", code="deferral_without_reason"
        )


@dataclass(frozen=True)
class EligibilityPolicy:
    """Service-configurable thresholds; defaults are conservative."""

    min_age_years: int = 18
    max_age_years: int = 65
    min_weight_kg: float = 50.0
    min_haemoglobin_female_g_l: int = 125
    min_haemoglobin_male_g_l: int = 135
    whole_blood_interval_days: int = 84
    platelet_interval_days: int = 14
    max_platelet_donations_per_year: int = 24


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason_codes: tuple[str, ...] = ()
    reassess_on: date | None = None
    notes: tuple[str, ...] = field(default=())


def _age_reassess_date(donor: Donor, policy: EligibilityPolicy) -> date:
    try:
        return donor.date_of_birth.replace(year=donor.date_of_birth.year + policy.min_age_years)
    except ValueError:
        # Born on 29 February: the birthday falls on 28 February in
        # non-leap years for eligibility purposes.
        return donor.date_of_birth.replace(
            year=donor.date_of_birth.year + policy.min_age_years, day=28
        )


@dataclass
class _Findings:
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reassess: list[date] = field(default_factory=list)

    def add(self, code: str, *, note: str = "", reassess_on: date | None = None) -> None:
        self.reasons.append(code)
        if note:
            self.notes.append(note)
        if reassess_on is not None:
            self.reassess.append(reassess_on)


def _check_deferral_and_age(
    donor: Donor, on: date, policy: EligibilityPolicy, findings: _Findings
) -> None:
    if donor.permanently_deferred:
        findings.add(
            "permanently_deferred",
            note=donor.deferral_reason or "permanent deferral on record",
        )
    if donor.deferred_until is not None and on < donor.deferred_until:
        findings.add(
            "temporarily_deferred",
            note=donor.deferral_reason,
            reassess_on=donor.deferred_until,
        )
    age = donor.age_on(on)
    if age < policy.min_age_years:
        findings.add("under_minimum_age", reassess_on=_age_reassess_date(donor, policy))
    elif age > policy.max_age_years:
        findings.add("over_maximum_age")


def _check_measurements(
    donor: Donor,
    policy: EligibilityPolicy,
    haemoglobin_g_l: int | None,
    findings: _Findings,
) -> None:
    if donor.weight_kg is None:
        findings.add("weight_not_recorded")
    elif donor.weight_kg < policy.min_weight_kg:
        findings.add("under_minimum_weight")
    if haemoglobin_g_l is None:
        findings.add("haemoglobin_not_measured")
        return
    threshold = (
        policy.min_haemoglobin_female_g_l
        if donor.sex is Sex.FEMALE
        else policy.min_haemoglobin_male_g_l
    )
    if haemoglobin_g_l < threshold:
        findings.add(
            "haemoglobin_below_threshold",
            note=f"{haemoglobin_g_l} g/L is below the {threshold} g/L threshold",
        )


def _check_intervals(
    *,
    on: date,
    policy: EligibilityPolicy,
    last_whole_blood_on: date | None,
    last_platelet_on: date | None,
    platelet_donations_last_year: int,
    for_platelets: bool,
    findings: _Findings,
) -> None:
    if for_platelets:
        if last_platelet_on is not None:
            earliest = last_platelet_on + timedelta(days=policy.platelet_interval_days)
            if on < earliest:
                findings.add("platelet_interval_not_met", reassess_on=earliest)
        if platelet_donations_last_year >= policy.max_platelet_donations_per_year:
            findings.add("platelet_annual_limit_reached")
    elif last_whole_blood_on is not None:
        earliest = last_whole_blood_on + timedelta(days=policy.whole_blood_interval_days)
        if on < earliest:
            findings.add("whole_blood_interval_not_met", reassess_on=earliest)


def evaluate_eligibility(
    donor: Donor,
    *,
    on: date,
    policy: EligibilityPolicy | None = None,
    haemoglobin_g_l: int | None = None,
    last_whole_blood_on: date | None = None,
    last_platelet_on: date | None = None,
    platelet_donations_last_year: int = 0,
    for_platelets: bool = False,
) -> Eligibility:
    """Assess whether ``donor`` may donate on ``on``.

    Every failed rule contributes its own reason code; the assessment
    never stops at the first failure, so staff see the full picture and
    the donor is not sent away repeatedly for one reason at a time.
    """
    policy = policy or EligibilityPolicy()
    findings = _Findings()
    _check_deferral_and_age(donor, on, policy, findings)
    _check_measurements(donor, policy, haemoglobin_g_l, findings)
    _check_intervals(
        on=on,
        policy=policy,
        last_whole_blood_on=last_whole_blood_on,
        last_platelet_on=last_platelet_on,
        platelet_donations_last_year=platelet_donations_last_year,
        for_platelets=for_platelets,
        findings=findings,
    )
    reassess_on = (
        max(findings.reassess) if findings.reassess and not donor.permanently_deferred else None
    )
    return Eligibility(
        eligible=not findings.reasons,
        reason_codes=tuple(findings.reasons),
        reassess_on=reassess_on,
        notes=tuple(findings.notes),
    )
