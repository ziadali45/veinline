"""Blood shortage playbook: days of cover, alert levels, actions.

One assessment judges one stock cell -- a component type and blood
group at one site -- by exact days of cover: issuable units divided
by exact daily use, a ``Fraction`` never rounded to a float. Alert
thresholds are policy per component, because a platelet shelf lives
days while frozen plasma lives a year: cover below the red floor is
red, below the amber floor is amber, at or above it is green (zero
daily use is unbounded cover and green, never zero days).

Escalation is immediate -- a cell that falls into a worse band is
that level at once. De-escalation has hysteresis so a level does not
flap on a single delivery: the cell must clear the exit threshold
(the band floor plus a component margin) and may step down only one
level per assessment, so red never jumps straight to green however
large the delivery. Each level prescribes playbook actions (donor
appeals, inter-site transfers, hospital notification, elective
triage) with an owner and cadence; recording an action outside the
level's playbook is refused by the store.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from math import ceil

from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_AVAILABLE_UNITS = 1_000_000
MAX_ACTION_UNITS = 1_000_000
# Daily use is exact: a cell issuing one unit a week is 1/7, and the
# ceiling keeps a mistyped denominator from inventing a shortage.
MAX_DAILY_USE = Fraction(100_000)


class AlertLevel(ParseableEnum):
    GREEN = "green"
    AMBER = "amber"
    RED = "red"

    @property
    def severity(self) -> int:
        return _SEVERITY[self]

    @property
    def alerting(self) -> bool:
        """Amber and red both demand playbook action; green does not."""
        return self is not AlertLevel.GREEN


_SEVERITY = {AlertLevel.GREEN: 0, AlertLevel.AMBER: 1, AlertLevel.RED: 2}
_STEP_DOWN = {AlertLevel.RED: AlertLevel.AMBER, AlertLevel.AMBER: AlertLevel.GREEN,
              AlertLevel.GREEN: AlertLevel.GREEN}


@dataclass(frozen=True)
class CoverThresholds:
    """Exact day floors for one component and its hysteresis margin.

    ``red_below``/``amber_below`` are exclusive floors: cover equal
    to a floor is the better level. ``exit_margin`` is added to a
    floor to leave the worse level, so entering amber at 4.9 days
    (red cells) and leaving it again needs 6.0, not 5.0.
    """

    red_below: Fraction
    amber_below: Fraction
    exit_margin: Fraction


THRESHOLDS: dict[ComponentType, CoverThresholds] = {
    # Red cells and whole blood: under 3 days red, under 5 amber.
    ComponentType.WHOLE_BLOOD: CoverThresholds(Fraction(3), Fraction(5), Fraction(1)),
    ComponentType.RED_CELLS: CoverThresholds(Fraction(3), Fraction(5), Fraction(1)),
    # Platelets turn over in days: under 2 red, under 3 amber, and
    # only half a day of margin or the shelf expires inside it.
    ComponentType.PLATELETS: CoverThresholds(Fraction(2), Fraction(3), Fraction(1, 2)),
    # Frozen components are a buffer stock: under a week red,
    # under a fortnight amber, two days to stand down.
    ComponentType.PLASMA: CoverThresholds(Fraction(7), Fraction(14), Fraction(2)),
    ComponentType.CRYOPRECIPITATE: CoverThresholds(Fraction(7), Fraction(14), Fraction(2)),
}


def thresholds_for(component_type: ComponentType) -> CoverThresholds:
    return THRESHOLDS[component_type]


def raw_level(component_type: ComponentType, cover: Fraction | None) -> AlertLevel:
    """Band for ``cover`` alone, before hysteresis; None is unbounded."""
    if cover is None:
        return AlertLevel.GREEN
    bands = thresholds_for(component_type)
    if cover < bands.red_below:
        return AlertLevel.RED
    return AlertLevel.AMBER if cover < bands.amber_below else AlertLevel.GREEN


def exit_threshold(component_type: ComponentType, level: AlertLevel) -> Fraction | None:
    """Cover needed to step down out of ``level``; green has no exit."""
    bands = thresholds_for(component_type)
    floors = {AlertLevel.RED: bands.red_below, AlertLevel.AMBER: bands.amber_below}
    floor = floors.get(level)
    return None if floor is None else floor + bands.exit_margin


def effective_level(component_type: ComponentType, cover: Fraction | None,
                    previous: AlertLevel | None) -> AlertLevel:
    """Level after hysteresis against the cell's previous level.

    Worsening (or no previous assessment) takes the raw band at
    once. Improving steps down one level only when cover clears
    that level's exit threshold; unbounded cover clears every exit
    but still steps down one level per assessment.
    """
    raw = raw_level(component_type, cover)
    if previous is None or raw.severity >= previous.severity:
        return raw
    needed = exit_threshold(component_type, previous)
    if cover is None or (needed is not None and cover >= needed):
        return _STEP_DOWN[previous]
    return previous


@dataclass(frozen=True, kw_only=True)
class ShortageAssessment(Noted):
    """One recorded stock-cell judgement; level frozen as decided.

    ``raw_level`` is the cover band and ``level`` the level after
    hysteresis against ``previous_level`` (empty text when this is
    the cell's first assessment). Both are stored, because the
    hysteresis decision is a historical fact: re-deriving it later
    from a changed chain would rewrite why the service stood at
    amber on the day. Cover and shortfalls derive live from the
    frozen inputs, so they can never disagree with the arithmetic.
    """

    assessment_id: str
    site_name: str
    component_type: ComponentType
    blood_group: BloodGroup
    available_units: int  # issuable now; reserved/quarantined excluded
    daily_use: Fraction  # exact units issued per day for this cell
    previous_level: str  # AlertLevel value, or "" for a first assessment
    raw_level: AlertLevel
    level: AlertLevel
    recorded_at: datetime
    actor: str

    @property
    def previous(self) -> AlertLevel | None:
        return AlertLevel.parse(self.previous_level) if self.previous_level else None


def validate_assessment(record: ShortageAssessment) -> ShortageAssessment:
    """Bound the inputs and prove the frozen levels match them.

    A record whose levels do not follow from its cover and previous
    level is refused, so a hand-built or corrupted row cannot claim
    green over an empty shelf.
    """
    require_int_range(record.available_units, "available_units",
                      minimum=0, maximum=MAX_AVAILABLE_UNITS)
    require_exact_in_band(record.daily_use, "daily_use", (Fraction(0), MAX_DAILY_USE))
    if record.previous_level and record.previous_level not in {
            level.value for level in AlertLevel}:
        reject(f"previous_level {record.previous_level!r} is not an alert level",
               "unknown_previous_level")
    cover = cover_days(record.available_units, record.daily_use)
    if raw_level(record.component_type, cover) is not record.raw_level:
        reject("raw_level does not match the days of cover", "level_mismatch")
    if effective_level(record.component_type, cover, record.previous) is not record.level:
        reject("level does not match cover and previous level hysteresis",
               "level_mismatch")
    return cleaned_record(record, assessment_id=require_identifier,
                          site_name=require_text, actor=require_text)


def cover_days(available_units: int, daily_use: Fraction) -> Fraction | None:
    """Exact days the cell lasts; None when daily use is zero."""
    require_int_range(available_units, "available_units",
                      minimum=0, maximum=MAX_AVAILABLE_UNITS)
    require_exact_in_band(daily_use, "daily_use", (Fraction(0), MAX_DAILY_USE))
    return None if daily_use == 0 else Fraction(available_units) / daily_use


def units_to_reach(available_units: int, daily_use: Fraction,
                   cover_floor: Fraction) -> int:
    """Whole units to add so cover reaches ``cover_floor`` days.

    Ceiling, never rounding: 4.9 days of red cells needs the unit
    that takes it to 5.0, and a fractional unit cannot be appealed
    for, transferred, or issued.
    """
    shortfall = ceil(cover_floor * daily_use) - available_units
    return max(0, shortfall)
