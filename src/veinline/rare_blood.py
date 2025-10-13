"""Rare blood programme: rare phenotypes, frozen stock, requests.

A rare phenotype is a named absence a patient can have an antibody
against -- Rh-null, Bombay, Jr(a-) and their peers -- with a planning
frequency kept as an exact ``Fraction``. Frequencies are population-
dependent (Bombay is roughly 1 in 10,000 in South Asia, far rarer in
Europe), so the catalogue records a planning figure, never a claim
about every population. Registry entries, frozen units, thaw/wash
checks, and international requests all key off these definitions: a
claimant must be typed negative for every defining antigen, and an
untyped antigen never matches a search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import TypeVar

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_int_range,
    require_optional_identifier,
    require_text,
    transition_refusal,
)

# Extended profile, reporting order; names are case-sensitive.
RARE_ANTIGEN_ORDER = (
    "D", "C", "c", "E", "e", "K", "k", "Kpa", "Kpb", "Jsa", "Jsb",
    "Fya", "Fyb", "Jka", "Jkb", "S", "s", "U", "M", "N", "Lea", "Leb",
    "Lua", "Lub", "Vel", "Lan", "Ata", "Hy", "Joa", "Jra", "Coa", "Cob",
    "Ge2", "Lwa", "H", "A", "B", "P", "P1", "Pk",
)
RARE_ANTIGENS = frozenset(RARE_ANTIGEN_ORDER)

# At or below 1 in 1,000 a phenotype is rare for programme purposes.
RARE_FREQUENCY_CEILING = Fraction(1, 1000)
_COUNTRY_CODE = re.compile(r"[A-Z]{2}")


class RarePhenotypeCode(ParseableEnum):
    """Catalogue codes, in reporting order (rarest systems first)."""

    RH_NULL = "rh_null"
    BOMBAY = "bombay"
    JR_A_NEGATIVE = "jr_a_negative"
    D_DOUBLE_MINUS = "d_double_minus"
    P_PHENOTYPE = "p_phenotype"
    AT_A_NEGATIVE = "at_a_negative"
    LAN_NEGATIVE = "lan_negative"
    HY_NEGATIVE = "hy_negative"
    JO_A_NEGATIVE = "jo_a_negative"
    VEL_NEGATIVE = "vel_negative"
    JK_NULL = "jk_null"
    LU_NULL = "lu_null"


@dataclass(frozen=True)
class RarePhenotypeDefinition:
    """One named rare phenotype and what claiming it requires.

    ``negative_antigens`` are the tested absences that define the
    phenotype; a registry entry or frozen unit may carry further
    typed negatives beside them, never fewer. ``frequency`` is the
    exact planning share of donors expected to have the phenotype.
    """

    code: RarePhenotypeCode
    label: str
    system: str
    negative_antigens: tuple[str, ...]
    antibody: str
    frequency: Fraction

    @property
    def percent(self) -> Fraction:
        return self.frequency * 100

    @property
    def per_million(self) -> Fraction:
        return self.frequency * 1_000_000

    @property
    def one_in(self) -> Fraction:
        """Exact ``1 in N`` denominator of the planning frequency."""
        return Fraction(1, 1) / self.frequency

    @property
    def tier(self) -> str:
        return frequency_tier(self.frequency)

    def expected_in(self, donors_screened: int) -> Fraction:
        """Exact expected matches among ``donors_screened`` donors."""
        require_int_range(donors_screened, "donors_screened", minimum=0,
                          maximum=100_000_000)
        return self.frequency * donors_screened

    def donors_to_screen_for_one(self) -> Fraction:
        """Screening volume whose expectation is exactly one match."""
        return self.one_in


def frequency_tier(frequency: Fraction) -> str:
    """Stocking tier for a frequency; above the ceiling is not rare."""
    if not isinstance(frequency, Fraction) or not 0 < frequency <= 1:
        reject(f"frequency {frequency!r} is not an exact share in (0, 1]",
               "bad_rare_frequency")
    if frequency <= Fraction(1, 100_000):
        return "ultra_rare"
    if frequency <= Fraction(1, 10_000):
        return "very_rare"
    return "rare" if frequency <= RARE_FREQUENCY_CEILING else "not_rare"


def _definition(code: RarePhenotypeCode, label: str, system: str, negatives: str,
                *, antibody: str, denominator: int) -> RarePhenotypeDefinition:
    return RarePhenotypeDefinition(code, label, system, tuple(negatives.split()),
                                   antibody, Fraction(1, denominator))


# Planning frequencies: Rh-null ~1/6,000,000 and p ~1/1,000,000 are
# the textbook orders of magnitude; Bombay uses the South Asian
# figure because that is where Bombay donors are found; Vel- and
# Lu(a-b-) sit near 1/4,000 and 1/3,000 in European donors. Every
# entry is at or below the 1/1,000 rarity ceiling by construction.
RARE_PHENOTYPES: tuple[RarePhenotypeDefinition, ...] = (
    _definition(RarePhenotypeCode.RH_NULL, "Rh-null", "Rh", "D C c E e",
                antibody="anti-Rh29", denominator=6_000_000),
    _definition(RarePhenotypeCode.BOMBAY, "Bombay (Oh)", "H", "H A B",
                antibody="anti-H", denominator=10_000),
    _definition(RarePhenotypeCode.JR_A_NEGATIVE, "Jr(a-)", "JR", "Jra",
                antibody="anti-Jra", denominator=100_000),
    _definition(RarePhenotypeCode.D_DOUBLE_MINUS, "D--", "Rh", "C c E e",
                antibody="anti-Rh17", denominator=100_000),
    _definition(RarePhenotypeCode.P_PHENOTYPE, "p (PP1Pk-)", "P1PK/GLOB", "P P1 Pk",
                antibody="anti-PP1Pk", denominator=1_000_000),
    _definition(RarePhenotypeCode.AT_A_NEGATIVE, "At(a-)", "Augustine", "Ata",
                antibody="anti-Ata", denominator=100_000),
    _definition(RarePhenotypeCode.LAN_NEGATIVE, "Lan-", "LAN", "Lan",
                antibody="anti-Lan", denominator=20_000),
    _definition(RarePhenotypeCode.HY_NEGATIVE, "Hy-", "Dombrock", "Hy",
                antibody="anti-Hy", denominator=10_000),
    _definition(RarePhenotypeCode.JO_A_NEGATIVE, "Jo(a-)", "Dombrock", "Joa",
                antibody="anti-Joa", denominator=10_000),
    _definition(RarePhenotypeCode.VEL_NEGATIVE, "Vel-", "VEL", "Vel",
                antibody="anti-Vel", denominator=4_000),
    _definition(RarePhenotypeCode.JK_NULL, "Jk(a-b-)", "Kidd", "Jka Jkb",
                antibody="anti-Jk3", denominator=4_000),
    _definition(RarePhenotypeCode.LU_NULL, "Lu(a-b-)", "Lutheran", "Lua Lub",
                antibody="anti-Lu3", denominator=3_000),
)
_DEFINITIONS = {definition.code: definition for definition in RARE_PHENOTYPES}


def definition_for(code: RarePhenotypeCode) -> RarePhenotypeDefinition:
    return _DEFINITIONS[code]


class PhenotypeClaim:
    """Mixin for records claiming a catalogue phenotype."""

    phenotype_code: RarePhenotypeCode

    @property
    def definition(self) -> RarePhenotypeDefinition:
        return definition_for(self.phenotype_code)


RecordT = TypeVar("RecordT")


def _cleaned(record: RecordT, **fields: object) -> RecordT:
    """cleaned_record with the shared actor cleaner spelled once."""
    return cleaned_record(record, actor=(require_text, "actor"), **fields)


def normalise_rare_antigens(names: tuple[str, ...]) -> tuple[str, ...]:
    """Validate an antigen profile, returned in reporting order."""
    cleaned = tuple(name.strip() for name in names)
    unknown = [name for name in cleaned if name not in RARE_ANTIGENS]
    if unknown:
        known = ", ".join(RARE_ANTIGEN_ORDER)
        reject(f"unknown rare antigen(s) {unknown}; expected from {known}",
               "unknown_rare_antigen")
    if len(set(cleaned)) != len(cleaned):
        reject("an antigen profile must not repeat an antigen",
               "duplicate_rare_antigen")
    return tuple(name for name in RARE_ANTIGEN_ORDER if name in cleaned)


def require_definition_antigens(code: RarePhenotypeCode,
                                negatives: tuple[str, ...]) -> tuple[str, ...]:
    """Normalise ``negatives``, refusing a claim missing its definition.

    A Jr(a-) registration typed only K-negative is not a Jr(a-)
    donor with extra typing; it is an unproven claim, refused here
    rather than searched as if the defining absence were tested.
    """
    ordered = normalise_rare_antigens(negatives)
    definition = definition_for(code)
    missing = [name for name in definition.negative_antigens if name not in ordered]
    if missing:
        reject(f"{definition.label} requires tested-negative {missing}",
               "missing_definition_antigens")
    return ordered


def matches_antigen_profile(negatives: tuple[str, ...],
                            required: tuple[str, ...]) -> bool:
    """True when every required antigen is typed negative in profile."""
    return set(normalise_rare_antigens(required)) <= set(negatives)


class RegistryStatus(ParseableEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class RareDonorRegistration(PhenotypeClaim):
    """One donor on the rare registry, with contact consent state.

    Consent is explicit and split: ``consent_contact`` allows recall
    for a matching patient, ``consent_international`` additionally
    allows the (de-identified) profile to be shared with other
    countries' rare-donor panels. Withdrawal clears both.
    """

    donor_id: str  # registered donor on the registry
    phenotype_code: RarePhenotypeCode  # phenotype claimed
    negative_antigens: tuple[str, ...]
    country_code: str
    centre: str
    status: RegistryStatus
    consent_contact: bool
    consent_international: bool
    registered_on: date
    actor: str
    notes: str = ""  # registry notes

    @property
    def contactable(self) -> bool:
        return self.status is RegistryStatus.ACTIVE and self.consent_contact


def validate_country_code(text: str, field: str = "country_code") -> str:
    """Two-letter country code, upper-cased; anything else refused."""
    cleaned = text.strip().upper()
    if not _COUNTRY_CODE.fullmatch(cleaned):
        reject(f"{field} {text!r} is not a two-letter country code",
               f"bad_{field}")
    return cleaned


def validate_registration(entry: RareDonorRegistration, *,
                          today: date) -> RareDonorRegistration:
    """Normalise a registration, refusing unproven or unconsented claims."""
    negatives = require_definition_antigens(entry.phenotype_code,
                                            entry.negative_antigens)
    if entry.registered_on > today:
        reject(f"registered_on {entry.registered_on.isoformat()} is in the future",
               "future_registered_on")
    if entry.consent_international and not entry.consent_contact:
        reject("international sharing consent needs contact consent first",
               "international_without_contact_consent")
    if entry.status is RegistryStatus.ACTIVE and not entry.consent_contact:
        reject("an active registry entry needs contact consent",
               "active_without_contact_consent")
    if entry.status is RegistryStatus.WITHDRAWN and (
            entry.consent_contact or entry.consent_international):
        reject("a withdrawn registry entry cannot keep consent flags",
               "withdrawn_with_consent")
    return _cleaned(
        entry, donor_id=require_identifier, centre=require_text,
        country_code=validate_country_code(entry.country_code),
        negative_antigens=negatives)


def extra_negative_count(negatives: tuple[str, ...],
                         required: tuple[str, ...]) -> int:
    """Typed negatives beyond the requirement: search breadth rank."""
    return len(set(negatives) - set(normalise_rare_antigens(required)))


def require_exact_in_band(value: Fraction, field: str,
                          band: tuple[Fraction, Fraction]) -> Fraction:
    """Exact value inside ``band``; floats and clamping never enter."""
    if not isinstance(value, Fraction):
        reject(f"{field} must be an exact Fraction", f"{field}_not_exact")
    if not band[0] <= value <= band[1]:
        reject(f"{field} {value} is outside the recordable range "
               f"{band[0]} to {band[1]}", f"implausible_{field}")
    return value


class GlycerolMethod(ParseableEnum):
    """High-glycerol (40%, -80C) or low-glycerol (20%, nitrogen) freezing."""

    HIGH_GLYCEROL = "high_glycerol"
    LOW_GLYCEROL = "low_glycerol"

    @property
    def nominal_pct(self) -> Fraction:
        return Fraction(40) if self is GlycerolMethod.HIGH_GLYCEROL else Fraction(20)

    @property
    def pct_band(self) -> tuple[Fraction, Fraction]:
        centre = self.nominal_pct
        return (centre - 5, centre + 5)

    @property
    def max_storage_celsius(self) -> Fraction:
        return Fraction(-65) if self is GlycerolMethod.HIGH_GLYCEROL else Fraction(-120)


class WashMethod(ParseableEnum):
    """Closed automated wash (14 days) or manual open wash (24 hours)."""

    AUTOMATED_CLOSED = "automated_closed"
    MANUAL_OPEN = "manual_open"

    @property
    def post_thaw_hours(self) -> int:
        return 14 * 24 if self is WashMethod.AUTOMATED_CLOSED else 24


class FrozenUnitStatus(ParseableEnum):
    FROZEN = "frozen"
    THAWED = "thawed"
    DISCARDED = "discarded"
    SHIPPED = "shipped"


# Frozen red cells keep for up to ten years glycerolised.
FROZEN_SHELF_LIFE_YEARS = 10
VOLUME_ML_BAND = (100, 500)


def derive_frozen_expiry(glycerolised_at: datetime) -> date:
    """Ten-year frozen expiry; 29 February lands on 28 February."""
    require_aware(glycerolised_at)
    frozen_on = glycerolised_at.date()
    try:
        return frozen_on.replace(year=frozen_on.year + FROZEN_SHELF_LIFE_YEARS)
    except ValueError:  # 29 February has no tenth anniversary
        return frozen_on.replace(year=frozen_on.year + FROZEN_SHELF_LIFE_YEARS, day=28)


@dataclass(frozen=True)
class FrozenRareUnit(PhenotypeClaim):
    """One glycerolised rare unit; source label may be another centre's."""

    frozen_unit_id: str  # frozen inventory label
    donor_id: str  # donor the unit came from
    phenotype_code: RarePhenotypeCode  # phenotype the unit answers
    blood_group: BloodGroup  # donor group, store-checked
    negative_antigens: tuple[str, ...]
    source_unit_id: str
    volume_ml: int
    glycerol_method: GlycerolMethod
    glycerol_pct: Fraction
    storage_location: str
    storage_celsius: Fraction
    status: FrozenUnitStatus
    glycerolised_at: datetime
    frozen_expires_on: date
    thawed_at: datetime | None
    post_thaw_expires_at: datetime | None
    actor: str
    notes: str = ""  # frozen unit notes

    def is_expired(self, on: date) -> bool:
        return self.status is FrozenUnitStatus.FROZEN and on > self.frozen_expires_on

    def remaining_frozen_days(self, on: date) -> int:
        return (self.frozen_expires_on - on).days


def validate_frozen_unit(unit: FrozenRareUnit) -> FrozenRareUnit:
    """Normalise a frozen unit, refusing method/expiry mismatches."""
    require_aware(unit.glycerolised_at)
    negatives = require_definition_antigens(unit.phenotype_code,
                                            unit.negative_antigens)
    require_int_range(unit.volume_ml, "volume_ml", minimum=VOLUME_ML_BAND[0],
                      maximum=VOLUME_ML_BAND[1])
    require_exact_in_band(unit.glycerol_pct, "glycerol_pct",
                          unit.glycerol_method.pct_band)
    require_exact_in_band(unit.storage_celsius, "storage_celsius",
                          (Fraction(-196), unit.glycerol_method.max_storage_celsius))
    latest = derive_frozen_expiry(unit.glycerolised_at)
    if not unit.glycerolised_at.date() < unit.frozen_expires_on <= latest:
        reject(f"frozen expiry {unit.frozen_expires_on.isoformat()} is outside "
               f"the ten-year window ending {latest.isoformat()}",
               "implausible_frozen_expiry")
    _require_thaw_state(unit)
    return _cleaned(
        unit, frozen_unit_id=require_identifier, donor_id=require_identifier,
        source_unit_id=require_identifier, storage_location=require_text,
        negative_antigens=negatives)


def _require_thaw_state(unit: FrozenRareUnit) -> None:
    """Status and thaw timestamps must tell the same story."""
    if unit.status is FrozenUnitStatus.FROZEN:
        if unit.thawed_at is not None or unit.post_thaw_expires_at is not None:
            reject("a frozen unit cannot carry thaw timestamps",
                   "thaw_timestamps_on_frozen_unit")
        return
    if unit.status is FrozenUnitStatus.SHIPPED:
        return  # shipped frozen or after thaw; either story is coherent
    if unit.status is FrozenUnitStatus.THAWED:
        if unit.thawed_at is None or unit.post_thaw_expires_at is None:
            reject("a thawed unit needs thaw and post-thaw expiry timestamps",
                   "thawed_without_timestamps")
        require_aware(unit.thawed_at)
        require_aware(unit.post_thaw_expires_at)
        if unit.post_thaw_expires_at <= unit.thawed_at:
            reject("post-thaw expiry must be after the thaw", "post_thaw_expiry_order")


class RareUnitEventKind(ParseableEnum):
    GLYCEROLISATION = "glycerolisation"
    DEGLYCEROLISATION = "deglycerolisation"


_EVENT_METHODS = {
    RareUnitEventKind.GLYCEROLISATION: frozenset(m.value for m in GlycerolMethod),
    RareUnitEventKind.DEGLYCEROLISATION: frozenset(m.value for m in WashMethod),
}


@dataclass(frozen=True)
class RareUnitEvent:
    """One (de)glycerolisation; glycerol_pct is added or residual."""

    event_id: str
    frozen_unit_id: str  # unit the event moved
    kind: RareUnitEventKind
    method: str
    occurred_at: datetime
    glycerol_pct: Fraction
    pre_volume_ml: int
    post_volume_ml: int
    actor: str
    notes: str = ""  # event notes


def validate_event(event: RareUnitEvent) -> RareUnitEvent:
    """Normalise an event, refusing a method its kind cannot claim."""
    require_aware(event.occurred_at)
    if event.method not in _EVENT_METHODS[event.kind]:
        allowed = ", ".join(sorted(_EVENT_METHODS[event.kind]))
        reject(f"{event.kind.value} method {event.method!r} is not one of {allowed}",
               "bad_rare_unit_method")
    require_exact_in_band(event.glycerol_pct, "glycerol_pct",
                          (Fraction(0), Fraction(50)))
    for field in ("pre_volume_ml", "post_volume_ml"):
        require_int_range(getattr(event, field), field,
                          minimum=VOLUME_ML_BAND[0], maximum=VOLUME_ML_BAND[1] + 100)
    return _cleaned(event, event_id=require_identifier,
                          frozen_unit_id=require_identifier)


# Thaw/wash release limits. Recovery is recovered red-cell volume
# over pre-freeze red-cell volume, exact: 182 of 210 mL is 260/3 %,
# and a float rounding that to 86.7 must never flip the 80% floor.
RECOVERY_FLOOR_PCT = Fraction(80)
HAEMOLYSIS_CEILING_PCT = Fraction(1)
HAEMATOCRIT_BAND_PCT = (Fraction(35), Fraction(65))
RESIDUAL_GLYCEROL_CEILING_PCT = Fraction(1)
PCT_BAND = (Fraction(0), Fraction(100))


@dataclass(frozen=True)
class ThawWashAssessment:
    """Quality verdict for one thaw/wash, with exact recovery."""

    recovery_pct: Fraction  # exact recovered share
    passed: bool  # every limit met
    reason_codes: tuple[str, ...]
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
    require_exact_in_band(haematocrit_pct, "haematocrit_pct", PCT_BAND)
    require_exact_in_band(haemolysis_pct, "haemolysis_pct", PCT_BAND)
    require_exact_in_band(residual_glycerol_pct, "residual_glycerol_pct", PCT_BAND)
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
class ThawWashCheck:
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
    reason_codes: tuple[str, ...]
    expires_at: datetime
    actor: str
    notes: str = ""  # wash check notes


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
    return _cleaned(check, check_id=require_identifier,
                    frozen_unit_id=require_identifier)


def build_thaw_check(check_id: str, frozen_unit_id: str, *, wash_method: WashMethod,
                     thawed_at: datetime, pre_freeze_rbc_ml: int,
                     recovered_rbc_ml: int, haematocrit_pct: Fraction,
                     haemolysis_pct: Fraction, residual_glycerol_pct: Fraction,
                     actor: str, notes: str = "") -> ThawWashCheck:
    """Assess and package one thaw/wash check in a single step."""
    draft = ThawWashCheck(
        check_id=check_id, frozen_unit_id=frozen_unit_id, checked_at=thawed_at,
        wash_method=wash_method, pre_freeze_rbc_ml=pre_freeze_rbc_ml,
        recovered_rbc_ml=recovered_rbc_ml, recovery_pct=Fraction(0),
        haematocrit_pct=haematocrit_pct, haemolysis_pct=haemolysis_pct,
        residual_glycerol_pct=residual_glycerol_pct, passed=False,
        reason_codes=(), expires_at=thawed_at, actor=actor, notes=notes)
    assessed = _assess_check(draft)
    return validate_thaw_check(replace(
        draft, recovery_pct=assessed.recovery_pct, passed=assessed.passed,
        reason_codes=assessed.reason_codes, expires_at=assessed.expires_at))


class RequestUrgency(ParseableEnum):
    ROUTINE = "routine"
    URGENT = "urgent"
    EMERGENCY = "emergency"

    @property
    def target_hours(self) -> int:
        return {RequestUrgency.ROUTINE: 14 * 24, RequestUrgency.URGENT: 72,
                RequestUrgency.EMERGENCY: 24}[self]


class RequestStatus(ParseableEnum):
    SUBMITTED = "submitted"
    SEARCHING = "searching"
    MATCHED = "matched"
    SHIPPED = "shipped"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    UNFULFILLED = "unfulfilled"

    @property
    def is_open(self) -> bool:
        return self in (RequestStatus.SUBMITTED, RequestStatus.SEARCHING,
                        RequestStatus.MATCHED, RequestStatus.SHIPPED)


# A request is searched, matched to a unit or donor, shipped, then
# fulfilled; cancellation/unfulfilled close it from the early states
# only, so a shipped unit can never quietly un-ship in the record.
_REQUEST_TRANSITIONS: dict[RequestStatus, frozenset[RequestStatus]] = {
    RequestStatus.SUBMITTED: frozenset({RequestStatus.SEARCHING,
                                        RequestStatus.CANCELLED,
                                        RequestStatus.UNFULFILLED}),
    RequestStatus.SEARCHING: frozenset({RequestStatus.MATCHED,
                                        RequestStatus.CANCELLED,
                                        RequestStatus.UNFULFILLED}),
    RequestStatus.MATCHED: frozenset({RequestStatus.SHIPPED,
                                      RequestStatus.CANCELLED}),
    RequestStatus.SHIPPED: frozenset({RequestStatus.FULFILLED}),
    RequestStatus.FULFILLED: frozenset(),
    RequestStatus.CANCELLED: frozenset(),
    RequestStatus.UNFULFILLED: frozenset(),
}


def request_transition_refusal(current: RequestStatus,
                               target: RequestStatus) -> str | None:
    """Stable refusal code for a status move, or None when allowed."""
    return transition_refusal(current, target, _REQUEST_TRANSITIONS,
                              entity="rare_request")


@dataclass(frozen=True)
class InternationalRareRequest(PhenotypeClaim):
    """One cross-border request for rare units.

    ``patient_ref`` is the requesting centre's opaque reference,
    never a name. ``matched_frozen_unit_id``/``matched_donor_id``
    record the primary match provenance; multi-unit cover is
    judged by the fulfilment assessment, not by one identifier.
    """

    request_id: str
    phenotype_code: RarePhenotypeCode  # phenotype requested
    required_antigens: tuple[str, ...]  # patient needs these negative
    blood_group: BloodGroup  # patient group
    units_needed: int  # units the centre asked for
    requesting_country: str
    requesting_centre: str
    patient_ref: str
    urgency: RequestUrgency
    status: RequestStatus
    requested_at: datetime
    needed_by: datetime
    matched_frozen_unit_id: str | None
    matched_donor_id: str | None
    actor: str
    notes: str = ""  # request notes

    def lead_time_hours(self, at: datetime) -> Fraction:
        """Exact hours from ``at`` to the deadline; negative is overdue."""
        require_aware(at)
        seconds = (self.needed_by - at).total_seconds()
        return Fraction(int(seconds), 3600)

    def within_target(self) -> bool:
        """Deadline inside the urgency target from the request moment."""
        return self.lead_time_hours(self.requested_at) <= self.urgency.target_hours


def validate_request(request: InternationalRareRequest) -> InternationalRareRequest:
    """Normalise a request, refusing impossible deadlines or matches."""
    require_aware(request.requested_at)
    require_aware(request.needed_by)
    required = require_definition_antigens(request.phenotype_code,
                                           request.required_antigens)
    require_int_range(request.units_needed, "units_needed", minimum=1, maximum=20)
    if request.needed_by <= request.requested_at:
        reject("needed_by must be after the request moment", "needed_by_not_future")
    if request.status in (RequestStatus.MATCHED, RequestStatus.SHIPPED,
                          RequestStatus.FULFILLED) and not (
            request.matched_frozen_unit_id or request.matched_donor_id):
        reject(f"a {request.status.value} request needs a matched unit or donor",
               "matched_without_match")
    if request.status in (RequestStatus.SHIPPED, RequestStatus.FULFILLED) and (
            not request.matched_frozen_unit_id):
        reject(f"a {request.status.value} request needs a shipped frozen unit",
               "shipped_without_unit")
    return _cleaned(
        request, request_id=require_identifier,
        requesting_centre=require_text, patient_ref=require_identifier,
        requesting_country=validate_country_code(
            request.requesting_country, "requesting_country"),
        required_antigens=required,
        matched_frozen_unit_id=require_optional_identifier(
            request.matched_frozen_unit_id, "matched_frozen_unit_id"),
        matched_donor_id=require_optional_identifier(
            request.matched_donor_id, "matched_donor_id"))


@dataclass(frozen=True)
class FulfilmentAssessment:
    """Can local frozen stock and registry donors cover a request?

    Each active registry donor is counted as one recallable unit;
    that assumption is stated here because a donor who gave last
    month may not be recallable, which the search's activity and
    deferral checks already narrow before this count is taken.
    """

    units_needed: int  # cover target
    frozen_available: int
    active_donors: int  # recallable registry donors
    frozen_cover: int
    donor_cover: int
    shortfall: int
    recommendation: str

    @property
    def can_fulfil_locally(self) -> bool:
        return self.shortfall == 0


def assess_fulfilment(request: InternationalRareRequest, *, frozen_available: int,
                      active_donors: int) -> FulfilmentAssessment:
    """Cover order: frozen stock first, donor recall, then escalation."""
    require_int_range(frozen_available, "frozen_available", minimum=0,
                      maximum=100_000)
    require_int_range(active_donors, "active_donors", minimum=0, maximum=100_000)
    frozen_cover = min(request.units_needed, frozen_available)
    donor_cover = min(request.units_needed - frozen_cover, active_donors)
    shortfall = request.units_needed - frozen_cover - donor_cover
    if frozen_cover == request.units_needed:
        recommendation = "frozen_stock"
    elif shortfall == 0:
        recommendation = "donor_recall"
    else:
        recommendation = "international_escalation"
    return FulfilmentAssessment(
        units_needed=request.units_needed, frozen_available=frozen_available,
        active_donors=active_donors, frozen_cover=frozen_cover,
        donor_cover=donor_cover, shortfall=shortfall,
        recommendation=recommendation)
