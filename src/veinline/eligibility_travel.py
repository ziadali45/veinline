"""Malaria travel deferral for advanced donor eligibility.

Regions carry a risk band; the deferral after return depends on the
band and the length of stay, with fever after return and an
incomplete prophylaxis course extending it. Split out of
``eligibility_adv``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.eligibility_common import (
    AdvFinding,
    catalogue_entry,
    collect_finding,
    dated_finding,
    require_not_future,
)
from veinline.failures import reject
from veinline.validation import ParseableEnum, require_int_range


class MalariaRisk(ParseableEnum):
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"
    NONE = "none"


@dataclass(frozen=True)
class TravelRegion:
    code: str
    name: str
    malaria_risk: MalariaRisk


def _region(code: str, name: str, risk: MalariaRisk) -> TravelRegion:
    return TravelRegion(code, name, risk)


TRAVEL_REGIONS: tuple[TravelRegion, ...] = (
    _region("west_africa", "West Africa", MalariaRisk.HIGH),
    _region("east_africa", "East Africa", MalariaRisk.HIGH),
    _region("central_africa", "Central Africa", MalariaRisk.HIGH),
    _region("mozambique", "Mozambique", MalariaRisk.HIGH),
    _region("papua_new_guinea", "Papua New Guinea", MalariaRisk.HIGH),
    _region("amazon_basin", "Amazon basin", MalariaRisk.HIGH),
    _region("south_asia", "South Asia", MalariaRisk.MODERATE),
    _region("southeast_asia", "Southeast Asia", MalariaRisk.MODERATE),
    _region("central_america", "Central America", MalariaRisk.MODERATE),
    _region("hispaniola", "Hispaniola", MalariaRisk.MODERATE),
    _region("middle_east_rural", "Rural Middle East", MalariaRisk.LOW),
    _region("andean_south_america", "Andean South America", MalariaRisk.LOW),
    _region("oceania_islands", "Oceania islands", MalariaRisk.LOW),
    _region("europe", "Europe", MalariaRisk.NONE),
)

_REGION_INDEX = {region.code: region for region in TRAVEL_REGIONS}

# Deferral days after return, by risk and stay band in nights:
# under a week, a week to four weeks, one to six months, over six
# months (long residence in an endemic region defers for years,
# because partial immunity can mask parasitaemia).
_TRAVEL_DAYS: dict[MalariaRisk, tuple[int, int, int, int]] = {
    MalariaRisk.HIGH: (90, 90, 180, 1095),
    MalariaRisk.MODERATE: (30, 30, 90, 365),
    MalariaRisk.LOW: (0, 0, 30, 90),
    MalariaRisk.NONE: (0, 0, 0, 0),
}
FEVER_AFTER_TRAVEL_DAYS = 365
INCOMPLETE_PROPHYLAXIS_DAYS = 28
_STAY_BAND_STARTS = (7, 28, 183)  # nights where the next band begins


def travel_region_by_code(code: str) -> TravelRegion:
    return catalogue_entry(_REGION_INDEX, code, "travel region", "unknown_travel_region")


def travel_deferral_days(region: TravelRegion, nights: int, *,
                         fever_after_return: bool = False,
                         prophylaxis_completed: bool = True) -> int:
    """Exact malaria deferral for one trip, before dating it."""
    require_int_range(nights, "travel_nights", minimum=1, maximum=3650,
                      code="implausible_travel_nights")
    if region.malaria_risk is MalariaRisk.NONE and (fever_after_return
                                                    or not prophylaxis_completed):
        reject(f"{region.code} carries no malaria risk; fever/prophylaxis flags "
               "do not apply", "travel_flags_without_risk")
    band = sum(nights >= start for start in _STAY_BAND_STARTS)
    days = _TRAVEL_DAYS[region.malaria_risk][band]
    if fever_after_return:
        days = max(days, FEVER_AFTER_TRAVEL_DAYS)
    if not prophylaxis_completed:
        days += INCOMPLETE_PROPHYLAXIS_DAYS
    return days


@dataclass(frozen=True)
class TravelInput:
    region: str
    returned_on: date
    nights: int
    fever_after_return: bool = False
    prophylaxis_completed: bool = True


def travel_findings(trips: tuple[TravelInput, ...], *, on: date) -> tuple[AdvFinding, ...]:
    """One finding per region visited, anchored to the latest return."""
    latest: dict[str, TravelInput] = {}
    for trip in trips:
        region = travel_region_by_code(trip.region)
        require_not_future(trip.returned_on, on, "returned_on")
        current = latest.get(region.code)
        if current is None or (trip.returned_on, trip.nights) > (current.returned_on,
                                                                  current.nights):
            latest[region.code] = trip
    findings: list[AdvFinding] = []
    for code in sorted(latest):
        trip = latest[code]
        region = travel_region_by_code(code)
        days = travel_deferral_days(
            region, trip.nights, fever_after_return=trip.fever_after_return,
            prophylaxis_completed=trip.prophylaxis_completed)
        if days == 0:
            continue
        detail = (f"returned from {region.name} ({region.malaria_risk.value} malaria "
                  f"risk) on {trip.returned_on} after {trip.nights} nights; "
                  f"{days}-day deferral")
        if trip.fever_after_return:
            detail += "; fever after return"
        if not trip.prophylaxis_completed:
            detail += "; prophylaxis course incomplete"
        finding = dated_finding(f"malaria_travel_{code}", "travel", trip.returned_on, days,
                         on, detail=detail)
        collect_finding(findings, finding)
    return tuple(findings)
