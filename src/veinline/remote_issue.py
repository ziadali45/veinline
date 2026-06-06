"""Remote blood fridge issue: satellite stock and electronic issue.

A remote fridge holds a small par stock of red cells away from the
laboratory and issues by electronic crossmatch only. Three questions
are exact: is the fridge at par group by group; may this patient be
issued to electronically from it now; and what must be replenished,
quarantined, or written off afterwards. Every issue freezes the stock
it was judged against. Stocked groups are O-, O+, A- and A+;
allocation takes exact group first, then compatible substitutes, and
spends O- on an Rh-positive patient only under emergency override.
Temperatures are exact ``Fraction`` values against the storage band
(2-6 C for red cells and whole blood, bounds included).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.cold_chain import band_for, exact_celsius
from veinline.crossmatch import CROSSMATCH_VALIDITY_HOURS, requires_crossmatch
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_int_range,
    require_text,
)

# Stocked groups in substitute preference order (exact group first).
STOCKED_GROUPS = (BloodGroup.O_NEG, BloodGroup.O_POS,
                  BloodGroup.A_NEG, BloodGroup.A_POS)
DEFAULT_PAR = {BloodGroup.O_NEG: 4, BloodGroup.O_POS: 6,
               BloodGroup.A_NEG: 2, BloodGroup.A_POS: 6}
_GROUP_FIELDS = {BloodGroup.O_NEG: "o_neg", BloodGroup.O_POS: "o_pos",
                 BloodGroup.A_NEG: "a_neg", BloodGroup.A_POS: "a_pos"}
# 72-hour sample window, half-open: age must be strictly under.
SAMPLE_VALIDITY_MINUTES = CROSSMATCH_VALIDITY_HOURS * 60
WASTAGE_THRESHOLD = Fraction(1, 20)  # above one in twenty received
# Excursion quarantine bounds: severe temperature, duration, or
# monitoring completeness under 19/20 of expected readings.
SEVERE_LOW_CELSIUS, SEVERE_HIGH_CELSIUS = Fraction(1), Fraction(10)
MAX_EXCURSION_MINUTES = 30
MIN_MONITORING_COMPLETENESS = Fraction(19, 20)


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


class ReplenishmentUrgency(ParseableEnum):
    NONE = "none"
    ROUTINE = "routine"
    URGENT = "urgent"

    @property
    def due_within_hours(self) -> int | None:
        return {ReplenishmentUrgency.NONE: None,
                ReplenishmentUrgency.ROUTINE: 24,
                ReplenishmentUrgency.URGENT: 4}[self]


@dataclass(frozen=True)
class ReplenishmentLine:
    group: BloodGroup
    remaining: int
    order_units: int


@dataclass(frozen=True)
class Replenishment(Reasoned):
    lines: tuple[ReplenishmentLine, ...]
    total_remaining: int
    total_order_units: int
    fill_rate_after: Fraction
    days_of_cover_before: Fraction
    days_of_cover_after: Fraction
    urgency: ReplenishmentUrgency


def assess_replenishment(stock: FridgeStock, allocation: RemoteAllocation,
                         temperature: TemperatureAssessment,
                         wastage: WastageAssessment) -> Replenishment:
    """What to send the fridge after this issue, and how fast.

    Order units restore each group to par from its post-issue
    remaining; a surplus group never offsets another group's
    shortfall. Urgent (4 hours) fires when O- is empty after issue,
    fill after issue is under half of par, or stock is quarantined;
    any other trigger -- below par, expiry risk (more than a quarter
    of remaining stock expiring within 48 hours), wastage above
    threshold, a monitoring gap -- is routine (24 hours).
    """
    taken = {line.group: line.units for line in allocation.lines}
    lines = tuple(ReplenishmentLine(
        group, stock.on_hand(group) - taken.get(group, 0),
        max(0, stock.par(group) - (stock.on_hand(group) - taken.get(group, 0))))
        for group in STOCKED_GROUPS)
    total_remaining = sum(line.remaining for line in lines)
    total_par = sum(stock.par(group) for group in STOCKED_GROUPS)
    fill_after = Fraction(total_remaining, total_par)
    # lines[0] is O-: STOCKED_GROUPS order is the published order.
    trigger_checks = (
        (any(line.order_units for line in lines), "below_par_after_issue"),
        (lines[0].remaining == 0, "o_neg_empty_after_issue"),
        (stock.expiring_within_48h * 4 > total_remaining > 0, "expiry_risk"),
        (temperature.quarantine, "temperature_quarantine"),
        (wastage.above_threshold, "wastage_above_threshold"),
        (temperature.monitoring_gap, "monitoring_gap"))
    reasons = _triggered(trigger_checks)
    if lines[0].remaining == 0 or fill_after < Fraction(1, 2) \
            or temperature.quarantine:
        urgency = ReplenishmentUrgency.URGENT
    elif reasons:
        urgency = ReplenishmentUrgency.ROUTINE
    else:
        urgency = ReplenishmentUrgency.NONE
    return Replenishment(
        lines, total_remaining, sum(line.order_units for line in lines), fill_after,
        Fraction(sum(stock.on_hand(g) for g in STOCKED_GROUPS),
                 stock.expected_daily_use),
        Fraction(total_remaining, stock.expected_daily_use), urgency,
        reason_codes=reasons)


def electronic_issue_reasons(stock: FridgeStock, issue: RemoteIssue,
                             temperature: TemperatureAssessment,
                             allocation: RemoteAllocation) -> tuple[str, ...]:
    """Why electronic issue from this fridge is refused, all reasons.

    Emergency override lifts only O- preservation; it never lifts a
    positive screen, a historical antibody, an unconfirmed group, an
    expired sample, quarantined stock, or an expired unit.
    """
    o_neg_held = bool(allocation.shortfall and allocation.o_neg_reserved_units
                      and issue.patient_group.rh_positive
                      and not issue.emergency_override)
    eligibility_checks = (
        (not requires_crossmatch(stock.component_type),
         "remote_component_unsupported"),
        (temperature.quarantine, "temperature_quarantine"),
        (not issue.antibody_screen_negative, "antibody_screen_not_negative"),
        (not issue.patient_group_confirmed, "patient_group_unconfirmed"),
        (issue.historical_antibody, "historical_antibody_present"),
        (issue.sample_age_minutes >= SAMPLE_VALIDITY_MINUTES, "sample_expired"),
        (issue.shortest_unit_expiry_hours <= 0, "unit_expired"),
        (bool(allocation.shortfall), "insufficient_compatible_stock"),
        (o_neg_held, "o_neg_preserved"))
    return _triggered(eligibility_checks)


@dataclass(frozen=True)
class RemoteIssueAssessment:
    stock: FridgeStock
    issue: RemoteIssue
    par: ParAssessment
    temperature: TemperatureAssessment
    wastage: WastageAssessment
    allocation: RemoteAllocation
    replenishment: Replenishment
    reason_codes: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.reason_codes

    @property
    def alert(self) -> bool:
        """Exit-1 standing: ineligible, below par, excursion, quarantine."""
        return not self.eligible or self.par.below_par \
            or self.temperature.excursion or self.temperature.quarantine


def assess_remote_issue(stock: FridgeStock, issue: RemoteIssue) -> RemoteIssueAssessment:
    """Judge one issue against its frozen stock snapshot, whole."""
    temperature = assess_temperature(stock)
    wastage = assess_wastage(stock)
    allocation = allocate_remote(stock, issue)
    return RemoteIssueAssessment(
        stock, issue, assess_par(stock), temperature, wastage, allocation,
        assess_replenishment(stock, allocation, temperature, wastage),
        electronic_issue_reasons(stock, issue, temperature, allocation))
