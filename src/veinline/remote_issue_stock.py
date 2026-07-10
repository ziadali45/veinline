"""Remote fridge par, temperature, wastage, and allocation.

Stock and issue records live in veinline.remote_issue_records and
are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.blood import BloodGroup, compatible
from veinline.cold_chain_excursion import band_for
from veinline.crossmatch import CROSSMATCH_VALIDITY_HOURS
from veinline.records import Reasoned
from veinline.remote_issue_records import (
    STOCKED_GROUPS,
    FridgeStock,
    RemoteIssue,
    validate_issue,
    validate_stock,
)
from veinline.validation import (
    ParseableEnum,
)

__all__ = [
    "DEFAULT_PAR",
    "MAX_EXCURSION_MINUTES",
    "MIN_MONITORING_COMPLETENESS",
    "SAMPLE_VALIDITY_MINUTES",
    "STOCKED_GROUPS",
    "WASTAGE_THRESHOLD",
    "AllocationLine",
    "FridgeStock",
    "GroupStock",
    "ParAssessment",
    "ParStatus",
    "RemoteAllocation",
    "RemoteIssue",
    "TemperatureAssessment",
    "WastageAssessment",
    "allocate_remote",
    "assess_par",
    "assess_temperature",
    "assess_wastage",
    "validate_issue",
    "validate_stock",
]

DEFAULT_PAR = {BloodGroup.O_NEG: 4, BloodGroup.O_POS: 6,
               BloodGroup.A_NEG: 2, BloodGroup.A_POS: 6}
# 72-hour sample window, half-open: age must be strictly under.
SAMPLE_VALIDITY_MINUTES = CROSSMATCH_VALIDITY_HOURS * 60
WASTAGE_THRESHOLD = Fraction(1, 20)  # above one in twenty received


# Excursion quarantine bounds: severe temperature, duration, or
# monitoring completeness under 19/20 of expected readings.
SEVERE_LOW_CELSIUS, SEVERE_HIGH_CELSIUS = Fraction(1), Fraction(10)
MAX_EXCURSION_MINUTES = 30
MIN_MONITORING_COMPLETENESS = Fraction(19, 20)

@dataclass(frozen=True)
class GroupStock:
    """Par standing of one stocked group."""

    group: BloodGroup
    on_hand: int
    par: int

    @property
    def shortfall(self) -> int:
        return max(0, self.par - self.on_hand)

    @property
    def surplus(self) -> int:
        return max(0, self.on_hand - self.par)

    @property
    def fill_rate(self) -> Fraction:
        return Fraction(self.on_hand, self.par)

    @property
    def below_par(self) -> bool:
        return self.on_hand < self.par

    @property
    def empty(self) -> bool:
        return self.on_hand == 0


class ParStatus(ParseableEnum):
    AT_PAR = "at_par"
    BELOW_PAR = "below_par"
    CRITICAL = "critical"


@dataclass(frozen=True)
class ParAssessment:
    groups: tuple[GroupStock, ...]
    total_on_hand: int
    total_par: int
    fill_rate: Fraction
    shortfall: int
    surplus: int
    below_par_groups: tuple[BloodGroup, ...]
    empty_groups: tuple[BloodGroup, ...]
    status: ParStatus

    @property
    def below_par(self) -> bool:
        return bool(self.below_par_groups)


def assess_par(stock: FridgeStock) -> ParAssessment:
    """Exact par standing: critical when O- is empty or fill under half."""
    groups = tuple(GroupStock(group, stock.on_hand(group), stock.par(group))
                   for group in STOCKED_GROUPS)
    total_on_hand = sum(item.on_hand for item in groups)
    total_par = sum(item.par for item in groups)
    fill_rate = Fraction(total_on_hand, total_par)
    below = tuple(item.group for item in groups if item.below_par)
    empty = tuple(item.group for item in groups if item.empty)
    if BloodGroup.O_NEG in empty or fill_rate < Fraction(1, 2):
        status = ParStatus.CRITICAL
    elif below:
        status = ParStatus.BELOW_PAR
    else:
        status = ParStatus.AT_PAR
    return ParAssessment(groups, total_on_hand, total_par, fill_rate,
                         sum(item.shortfall for item in groups),
                         sum(item.surplus for item in groups), below, empty, status)


def _triggered(checks: tuple[tuple[bool, str], ...]) -> tuple[str, ...]:
    """Reason codes whose condition fired, in published order."""
    return tuple(code for fired, code in checks if fired)


@dataclass(frozen=True)
class TemperatureAssessment(Reasoned):
    """Excursion and monitoring verdict; reason codes quarantine."""

    band_low_celsius: Fraction
    band_high_celsius: Fraction
    excursion: bool
    direction: str  # none, low, high, or both
    max_deviation_celsius: Fraction
    current_out_of_band: bool
    monitoring_completeness: Fraction
    monitoring_gap: bool

    @property
    def quarantine(self) -> bool:
        return bool(self.reason_codes)


def assess_temperature(stock: FridgeStock) -> TemperatureAssessment:
    """Judge readings against the band, bounds included.

    Any reading outside 2-6 C is an excursion. Quarantine -- stock
    must not be issued -- fires on a severe temperature (below 1 C or
    above 10 C), more than 30 minutes out of band in total, an
    excursion alarm nobody acknowledged, or monitoring completeness
    under 19/20. A short, acknowledged, fully monitored excursion is
    recorded and alerted but does not quarantine.
    """
    band_low, band_high = band_for(stock.component_type)
    low = stock.min_temperature_celsius < band_low
    high = stock.max_temperature_celsius > band_high
    direction = "both" if low and high else "low" if low else "high" if high else "none"
    deviation = max(band_low - stock.min_temperature_celsius,
                    stock.max_temperature_celsius - band_high, Fraction(0))
    completeness = Fraction(stock.readings_recorded, stock.readings_expected)
    quarantine_checks = (
        (stock.min_temperature_celsius < SEVERE_LOW_CELSIUS, "temperature_severe_low"),
        (stock.max_temperature_celsius > SEVERE_HIGH_CELSIUS, "temperature_severe_high"),
        (stock.minutes_out_of_band > MAX_EXCURSION_MINUTES,
         "excursion_duration_exceeded"),
        ((low or high) and not stock.alarm_acknowledged, "excursion_unacknowledged"),
        (completeness < MIN_MONITORING_COMPLETENESS, "monitoring_incomplete"))
    return TemperatureAssessment(
        band_low, band_high, low or high, direction, deviation,
        not band_low <= stock.current_temperature_celsius <= band_high,
        completeness, stock.readings_recorded < stock.readings_expected,
        reason_codes=_triggered(quarantine_checks))


@dataclass(frozen=True)
class WastageAssessment:
    """Exact wastage against units received into the fridge."""

    wasted: int
    wastage_rate: Fraction | None
    expired_share: Fraction | None
    temperature_share: Fraction | None
    damaged_share: Fraction | None
    above_threshold: bool


def assess_wastage(stock: FridgeStock) -> WastageAssessment:
    """Wastage rate and cause shares; no receipts means no rate."""
    wasted = stock.expired_wasted + stock.temperature_wasted + stock.damaged_wasted
    rate = Fraction(wasted, stock.units_received) if stock.units_received else None

    def share(part: int) -> Fraction | None:
        return Fraction(part, wasted) if wasted else None

    return WastageAssessment(wasted, rate, share(stock.expired_wasted),
                             share(stock.temperature_wasted),
                             share(stock.damaged_wasted),
                             rate is not None and rate > WASTAGE_THRESHOLD)


@dataclass(frozen=True)
class AllocationLine:
    group: BloodGroup
    units: int


@dataclass(frozen=True)
class RemoteAllocation:
    lines: tuple[AllocationLine, ...]
    requested: int
    allocated: int
    exact_units: int
    substitute_units: int
    o_neg_units: int
    o_neg_reserved_units: int

    @property
    def shortfall(self) -> int:
        return self.requested - self.allocated

    @property
    def complete(self) -> bool:
        return self.shortfall == 0


def _allocation_order(stock: FridgeStock, issue: RemoteIssue) -> tuple[BloodGroup, ...]:
    """Exact group, then compatible substitutes, O- preserved last.

    O- may serve an Rh-negative patient (who cannot take Rh-positive
    stock) or any patient under emergency override; for an
    Rh-positive patient without override it is held back entirely,
    and the units held back are reported, never silently spent.
    """
    substitutes = [group for group in STOCKED_GROUPS
                   if group is not issue.patient_group
                   and compatible(group, issue.patient_group, stock.component_type)]
    # Rh-matched before Rh-negative, non-O before O (preserve the
    # universal groups), O- last of all.
    substitutes.sort(key=lambda group: (group is BloodGroup.O_NEG,
                                        not group.rh_positive,
                                        group.abo.value == "O",
                                        STOCKED_GROUPS.index(group)))
    order = [issue.patient_group, *substitutes] \
        if issue.patient_group in STOCKED_GROUPS else substitutes
    if issue.patient_group.rh_positive and not issue.emergency_override:
        order = [group for group in order if group is not BloodGroup.O_NEG]
    return tuple(order)


def allocate_remote(stock: FridgeStock, issue: RemoteIssue) -> RemoteAllocation:
    """Greedy exact-first allocation over stocked groups, by count.

    Within a group the fridge issues first-expiry-first-out; this
    allocation decides the group mix. A shortfall is reported with
    the O- units preservation held back, so the laboratory can see
    whether an override or a delivery is the answer.
    """
    remaining = issue.units_requested
    lines: list[AllocationLine] = []
    for group in _allocation_order(stock, issue):
        taken = min(stock.on_hand(group), remaining)
        if taken:
            lines.append(AllocationLine(group, taken))
            remaining -= taken
    allocated = issue.units_requested - remaining
    exact = sum(line.units for line in lines if line.group is issue.patient_group)
    o_neg = sum(line.units for line in lines if line.group is BloodGroup.O_NEG)
    reserved = stock.on_hand(BloodGroup.O_NEG) \
        if issue.patient_group.rh_positive and not issue.emergency_override else 0
    return RemoteAllocation(tuple(lines), issue.units_requested, allocated,
                            exact, allocated - exact, o_neg, reserved)
