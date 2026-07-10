"""Remote fridge stock and issue records with validation.

Split from veinline.remote_issue_stock, which keeps par,
temperature, wastage, and allocation assessment and re-exports
these names."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.cold_chain_excursion import band_for, exact_celsius
from veinline.crossmatch import requires_crossmatch
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import (
    cleaned_record,
    require_identifier,
    require_int_range,
    require_text,
)

# Stocked groups in substitute preference order (exact group first).
STOCKED_GROUPS = (BloodGroup.O_NEG, BloodGroup.O_POS,
                  BloodGroup.A_NEG, BloodGroup.A_POS)
_GROUP_FIELDS = {BloodGroup.O_NEG: "o_neg", BloodGroup.O_POS: "o_pos",
                 BloodGroup.A_NEG: "a_neg", BloodGroup.A_POS: "a_pos"}


@dataclass(frozen=True)
class FridgeStock:
    """One fridge stock snapshot, frozen at the moment of an issue."""

    stock_id: str
    fridge_id: str
    site_name: str
    component_type: ComponentType
    o_neg_on_hand: int
    o_neg_par: int
    o_pos_on_hand: int
    o_pos_par: int
    a_neg_on_hand: int
    a_neg_par: int
    a_pos_on_hand: int
    a_pos_par: int
    expiring_within_48h: int
    units_received: int
    expired_wasted: int
    temperature_wasted: int
    damaged_wasted: int
    current_temperature_celsius: Fraction
    min_temperature_celsius: Fraction
    max_temperature_celsius: Fraction
    minutes_out_of_band: int
    longest_excursion_minutes: int
    readings_expected: int
    readings_recorded: int
    alarm_acknowledged: bool
    expected_daily_use: Fraction
    recorded_at: datetime
    recorded_by: str

    def on_hand(self, group: BloodGroup) -> int:
        return int(getattr(self, f"{_GROUP_FIELDS[group]}_on_hand"))

    def par(self, group: BloodGroup) -> int:
        return int(getattr(self, f"{_GROUP_FIELDS[group]}_par"))


@dataclass(frozen=True)
class RemoteIssue(Noted):
    """One electronic-issue request judged against a stock snapshot."""

    issue_id: str
    stock_id: str
    patient_ref: str
    patient_group: BloodGroup
    units_requested: int
    antibody_screen_negative: bool
    patient_group_confirmed: bool
    historical_antibody: bool
    sample_age_minutes: int
    shortest_unit_expiry_hours: int
    emergency_override: bool
    issued_at: datetime
    actor: str


def _count(value: int, field: str, maximum: int = 500) -> int:
    return require_int_range(value, field, minimum=0, maximum=maximum)


def validate_stock(stock: FridgeStock) -> FridgeStock:
    """Normalise a snapshot, refusing incoherent counts and readings."""
    require_aware(stock.recorded_at)
    cleaned = cleaned_record(stock, stock_id=require_identifier,
                             fridge_id=require_identifier, site_name=require_text,
                             recorded_by=require_text)
    if not requires_crossmatch(cleaned.component_type):
        reject(f"remote fridge stocks red-cell components, not "
               f"{cleaned.component_type.value}", "remote_component_unsupported")
    for group in STOCKED_GROUPS:
        _count(cleaned.on_hand(group), f"{_GROUP_FIELDS[group]}_on_hand", 200)
        require_int_range(cleaned.par(group), f"{_GROUP_FIELDS[group]}_par",
                          minimum=1, maximum=200)
    for field in ("expiring_within_48h", "units_received", "expired_wasted",
                  "temperature_wasted", "damaged_wasted"):
        _count(int(getattr(cleaned, field)), field, 100000)
    if cleaned.expiring_within_48h > sum(cleaned.on_hand(g) for g in STOCKED_GROUPS):
        reject("expiring units exceed units on hand", "expiring_exceeds_on_hand")
    wasted = cleaned.expired_wasted + cleaned.temperature_wasted + cleaned.damaged_wasted
    if wasted > cleaned.units_received:
        reject("wasted units exceed units received", "wastage_exceeds_received")
    for field in ("current_temperature_celsius", "min_temperature_celsius",
                  "max_temperature_celsius"):
        exact_celsius(getattr(cleaned, field), field)
    if not cleaned.min_temperature_celsius <= cleaned.current_temperature_celsius \
            <= cleaned.max_temperature_celsius:
        reject("current temperature outside recorded min/max", "temperature_range_incoherent")
    _count(cleaned.minutes_out_of_band, "minutes_out_of_band", 10080)
    _count(cleaned.longest_excursion_minutes, "longest_excursion_minutes", 10080)
    if cleaned.longest_excursion_minutes > cleaned.minutes_out_of_band:
        reject("longest excursion exceeds total out-of-band minutes",
               "excursion_minutes_incoherent")
    band_low, band_high = band_for(cleaned.component_type)
    excursion = cleaned.min_temperature_celsius < band_low \
        or cleaned.max_temperature_celsius > band_high
    if excursion and cleaned.minutes_out_of_band == 0:
        reject("excursion temperatures need out-of-band minutes", "excursion_minutes_missing")
    if not excursion and cleaned.minutes_out_of_band > 0:
        reject("out-of-band minutes without excursion temperatures",
               "excursion_minutes_unexplained")
    require_int_range(cleaned.readings_expected, "readings_expected",
                      minimum=1, maximum=100000)
    _count(cleaned.readings_recorded, "readings_recorded", 100000)
    if cleaned.readings_recorded > cleaned.readings_expected:
        reject("recorded readings exceed expected readings", "readings_exceed_expected")
    if not isinstance(cleaned.expected_daily_use, Fraction) \
            or cleaned.expected_daily_use <= 0:
        reject("expected_daily_use must be a positive exact fraction",
               "expected_daily_use_out_of_range")
    return cleaned


def validate_issue(issue: RemoteIssue) -> RemoteIssue:
    """Normalise an issue request; eligibility itself is assessed."""
    require_aware(issue.issued_at)
    checked = cleaned_record(issue, issue_id=require_identifier,
                             stock_id=require_identifier, patient_ref=require_text,
                             actor=require_text)
    require_int_range(checked.units_requested, "units_requested", minimum=1, maximum=20)
    _count(checked.sample_age_minutes, "sample_age_minutes", 100000)
    _count(checked.shortest_unit_expiry_hours, "shortest_unit_expiry_hours", 100000)
    return checked



