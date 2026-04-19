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

from veinline import blood, validation
from veinline.failures import reject
from veinline.records import Noted

MAX_AVAILABLE_UNITS = 1_000_000
MAX_ACTION_UNITS = 1_000_000
# Daily use is exact: a cell issuing one unit a week is 1/7, and the
# ceiling keeps a mistyped denominator from inventing a shortage.
MAX_DAILY_USE = Fraction(100_000)


class AlertLevel(validation.ParseableEnum):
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


THRESHOLDS: dict[blood.ComponentType, CoverThresholds] = {
    # Red cells and whole blood: under 3 days red, under 5 amber.
    blood.ComponentType.WHOLE_BLOOD: CoverThresholds(Fraction(3), Fraction(5), Fraction(1)),
    blood.ComponentType.RED_CELLS: CoverThresholds(Fraction(3), Fraction(5), Fraction(1)),
    # Platelets turn over in days: under 2 red, under 3 amber, and
    # only half a day of margin or the shelf expires inside it.
    blood.ComponentType.PLATELETS: CoverThresholds(Fraction(2), Fraction(3), Fraction(1, 2)),
    # Frozen components are a buffer stock: under a week red,
    # under a fortnight amber, two days to stand down.
    blood.ComponentType.PLASMA: CoverThresholds(Fraction(7), Fraction(14), Fraction(2)),
    blood.ComponentType.CRYOPRECIPITATE: CoverThresholds(Fraction(7), Fraction(14), Fraction(2)),
}


def thresholds_for(component_type: blood.ComponentType) -> CoverThresholds:
    return THRESHOLDS[component_type]


def raw_level(component_type: blood.ComponentType, cover: Fraction | None) -> AlertLevel:
    """Band for ``cover`` alone, before hysteresis; None is unbounded."""
    if cover is None:
        return AlertLevel.GREEN
    cover_bands = thresholds_for(component_type)
    if cover < cover_bands.red_below:
        return AlertLevel.RED
    return AlertLevel.AMBER if cover < cover_bands.amber_below else AlertLevel.GREEN


def exit_threshold(component_type: blood.ComponentType, level: AlertLevel) -> Fraction | None:
    """Cover needed to step down out of ``level``; green has no exit."""
    bands = thresholds_for(component_type)
    floors = {AlertLevel.RED: bands.red_below, AlertLevel.AMBER: bands.amber_below}
    floor = floors.get(level)
    return None if floor is None else floor + bands.exit_margin


def effective_level(component_type: blood.ComponentType, cover: Fraction | None,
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
    component_type: blood.ComponentType
    blood_group: blood.BloodGroup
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
    _checked_inputs(record.available_units, record.daily_use)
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
    return validation.cleaned_record(record, assessment_id=validation.require_identifier,
                          site_name=validation.require_text, actor=validation.require_text)


def cover_days(available_units: int, daily_use: Fraction) -> Fraction | None:
    """Exact days the cell lasts; None when daily use is zero."""
    _checked_inputs(available_units, daily_use)
    return None if daily_use == 0 else Fraction(available_units) / daily_use


def _checked_inputs(available_units: int, daily_use: Fraction) -> None:
    validation.require_int_range(available_units, "available_units",
                      minimum=0, maximum=MAX_AVAILABLE_UNITS)
    validation.require_exact_in_band(daily_use, "daily_use", (Fraction(0), MAX_DAILY_USE))


def judge_assessment(assessment_id: str, site_name: str, *,
                     component_type: blood.ComponentType, blood_group: blood.BloodGroup,
                     available_units: int, daily_use: Fraction,
                     previous: AlertLevel | None, recorded_at: datetime,
                     actor: str, notes: str = "") -> ShortageAssessment:
    """Build an assessment with levels hysteresis decides, validated.

    The one construction path for a judged cell: the store supplies
    the chained previous level, tests supply theirs, and neither
    can freeze a level the cover does not support.
    """
    cover = cover_days(available_units, daily_use)
    return validate_assessment(ShortageAssessment(
        assessment_id=assessment_id, site_name=site_name,
        component_type=component_type, blood_group=blood_group,
        available_units=available_units, daily_use=daily_use,
        previous_level=previous.value if previous else "",
        raw_level=raw_level(component_type, cover),
        level=effective_level(component_type, cover, previous),
        recorded_at=recorded_at, actor=actor, notes=notes))


def units_to_reach(available_units: int, daily_use: Fraction,
                   cover_floor: Fraction) -> int:
    """Whole units to add so cover reaches ``cover_floor`` days.

    Ceiling, never rounding: 4.9 days of red cells needs the unit
    that takes it to 5.0, and a fractional unit cannot be appealed
    for, transferred, or issued.
    """
    shortfall = ceil(cover_floor * daily_use) - available_units
    return max(0, shortfall)


@dataclass(frozen=True)
class CellStanding:
    """Derived standing of one assessment: cover, gaps, direction."""

    record: ShortageAssessment
    cover: Fraction | None  # exact days; None is unbounded
    units_to_amber: int  # to leave red (reach the red floor)
    units_to_green: int  # to reach the amber floor (raw green)
    units_to_exit: int  # to clear this level's hysteresis exit
    surplus_above_green: int  # whole units beyond the green floor
    cover_ratio: Fraction | None  # cover / amber floor; 1 is green
    direction: str  # escalated, de-escalated, held, unchanged, first
    substitutes: tuple[blood.BloodGroup, ...]  # compatible groups besides its own
    universal_donor: bool  # this cell can supply every recipient group
    units_after_one_day: Fraction  # exact stock after one day at daily use

    @property
    def level(self) -> AlertLevel:
        return self.record.level


def standing(record: ShortageAssessment) -> CellStanding:
    """Judge a validated assessment; every gap is whole units."""
    checked = validate_assessment(record)
    cell_bands = thresholds_for(checked.component_type)
    cover = cover_days(checked.available_units, checked.daily_use)
    exit_floor = exit_threshold(checked.component_type, checked.level)
    previous = checked.previous
    if previous is None:
        direction = "first"
    elif checked.level.severity > previous.severity:
        direction = "escalated"
    elif checked.level.severity < previous.severity:
        direction = "de-escalated"
    elif checked.raw_level is not checked.level:
        direction = "held"  # raw band improved, hysteresis kept the level
    else:
        direction = "unchanged"
    green_units = ceil(cell_bands.amber_below * checked.daily_use)

    def to_floor(floor: Fraction) -> int:
        return units_to_reach(checked.available_units, checked.daily_use, floor)

    return CellStanding(
        record=checked, cover=cover, units_to_amber=to_floor(cell_bands.red_below),
        units_to_green=to_floor(cell_bands.amber_below),
        units_to_exit=0 if exit_floor is None else to_floor(exit_floor),
        surplus_above_green=max(0, checked.available_units - green_units),
        cover_ratio=None if cover is None else cover / cell_bands.amber_below,
        direction=direction,
        substitutes=substitute_groups(checked.component_type, checked.blood_group),
        universal_donor=blood.is_universal_donor(checked.blood_group,
                                           checked.component_type),
        units_after_one_day=projected_units(checked, Fraction(1)))


class ActionKind(validation.ParseableEnum):
    ROUTINE_STOCKTAKE = "routine_stocktake"
    TARGETED_GROUP_APPEAL = "targeted_group_appeal"
    DONOR_APPEAL = "donor_appeal"
    INTER_SITE_TRANSFER = "inter_site_transfer"
    HOSPITAL_NOTIFICATION = "hospital_notification"
    ELECTIVE_TRIAGE_REVIEW = "elective_triage_review"
    ELECTIVE_DEFERRAL = "elective_deferral"
    EMERGENCY_STOCK_REVIEW = "emergency_stock_review"
    STAND_DOWN_NOTICE = "stand_down_notice"

    @property
    def moves_units(self) -> bool:
        """Appeals and transfers are counted in whole units sought."""
        return self in (ActionKind.TARGETED_GROUP_APPEAL, ActionKind.DONOR_APPEAL,
                        ActionKind.INTER_SITE_TRANSFER)

    @property
    def is_communication(self) -> bool:
        """Hospital-facing entries form the communication log."""
        return self in (ActionKind.HOSPITAL_NOTIFICATION, ActionKind.STAND_DOWN_NOTICE)


@dataclass(frozen=True)
class PlaybookStep:
    """One prescribed action: who owns it and how often it repeats."""

    kind: ActionKind
    owner: str
    cadence_hours: int
    guidance: str


def _step(kind: ActionKind, owner: str, cadence: int, guidance: str) -> PlaybookStep:
    return PlaybookStep(kind, owner, cadence, guidance)


PLAYBOOK: dict[AlertLevel, tuple[PlaybookStep, ...]] = {
    AlertLevel.GREEN: (
        _step(ActionKind.ROUTINE_STOCKTAKE, "inventory lead", 24,
              "daily stocktake; no appeal, transfer, or triage change"),
        _step(ActionKind.STAND_DOWN_NOTICE, "transfusion manager", 24,
              "tell hospitals the alert is stood down and electives proceed"),
    ),
    AlertLevel.AMBER: (
        _step(ActionKind.TARGETED_GROUP_APPEAL, "donor recruitment", 24,
              "appeal to donors of the short group for the units_to_green gap"),
        _step(ActionKind.INTER_SITE_TRANSFER, "inventory lead", 12,
              "request transfer of the units_to_green gap from a green site"),
        _step(ActionKind.HOSPITAL_NOTIFICATION, "transfusion manager", 24,
              "notify hospitals of amber cover and elective review threshold"),
        _step(ActionKind.ELECTIVE_TRIAGE_REVIEW, "transfusion practitioner", 24,
              "consultant-review elective cases needing over 2 units of the cell"),
        _step(ActionKind.ROUTINE_STOCKTAKE, "inventory lead", 12,
              "stocktake twice daily until the exit threshold clears"),
    ),
    AlertLevel.RED: (
        _step(ActionKind.DONOR_APPEAL, "donor recruitment", 12,
              "general donor appeal plus targeted recall of the short group"),
        _step(ActionKind.TARGETED_GROUP_APPEAL, "donor recruitment", 12,
              "direct recall of lapsed donors of the short group"),
        _step(ActionKind.INTER_SITE_TRANSFER, "inventory lead", 6,
              "urgent transfer request; escalate unfilled after 6 hours"),
        _step(ActionKind.HOSPITAL_NOTIFICATION, "transfusion manager", 12,
              "notify hospitals of red cover, deferral rule, and next update"),
        _step(ActionKind.ELECTIVE_DEFERRAL, "transfusion practitioner", 12,
              "defer non-urgent elective cases needing the short cell"),
        _step(ActionKind.EMERGENCY_STOCK_REVIEW, "transfusion manager", 6,
              "review emergency stock and universal-group substitution"),
    ),
}


def playbook_for(level: AlertLevel) -> tuple[PlaybookStep, ...]:
    return PLAYBOOK[level]


def prescribed_kinds(level: AlertLevel) -> tuple[ActionKind, ...]:
    return tuple(step.kind for step in PLAYBOOK[level])


def missing_actions(level: AlertLevel,
                    recorded: tuple[ActionKind, ...]) -> tuple[ActionKind, ...]:
    """Prescribed kinds with no recorded action yet, playbook order."""
    done = set(recorded)
    return tuple(kind for kind in prescribed_kinds(level) if kind not in done)


@dataclass(frozen=True)
class ElectiveGuidance:
    """Elective triage rule for a level; urgent work always proceeds."""

    decision: str  # proceed, consultant_review, defer_non_urgent
    review_above_units: int | None  # None: no review threshold applies
    guidance: str


ELECTIVE_GUIDANCE: dict[AlertLevel, ElectiveGuidance] = {
    AlertLevel.GREEN: ElectiveGuidance(
        "proceed", None, "elective cases proceed without shortage review"),
    AlertLevel.AMBER: ElectiveGuidance(
        "consultant_review", 2,
        "elective cases needing over 2 units of the cell need consultant review"),
    AlertLevel.RED: ElectiveGuidance(
        "defer_non_urgent", 0,
        "defer non-urgent elective cases needing the cell; urgent and "
        "emergency cases proceed and are reviewed after issue"),
}


def elective_guidance(level: AlertLevel) -> ElectiveGuidance:
    return ELECTIVE_GUIDANCE[level]


@dataclass(frozen=True, kw_only=True)
class ShortageAction(Noted):
    """One recorded playbook action against an assessment.

    Hospital-facing kinds carry the hospital, channel, and whether
    the hospital acknowledged; together they are the communication
    log. Other kinds must leave those fields empty, and unit-moving
    kinds must state whole units, so the log cannot blur an appeal
    for 10 units into a phone call.
    """

    action_id: str
    assessment_id: str
    kind: ActionKind
    units: int = 0  # units appealed for / requested / moved
    hospital_name: str = ""
    channel: str = ""  # phone, email, portal, meeting
    acknowledged: bool = False
    recorded_at: datetime
    actor: str


CHANNELS = frozenset({"phone", "email", "portal", "meeting"})


def validate_action(action: ShortageAction) -> ShortageAction:
    """Cross-field rules for one action; level fit is the store's."""
    validation.require_int_range(action.units, "units", minimum=0, maximum=MAX_ACTION_UNITS)
    hospital = action.hospital_name.strip()
    channel = action.channel.strip().lower()
    if action.kind.moves_units and action.units < 1:
        reject(f"{action.kind.value} must state whole units sought", "units_required")
    if not action.kind.moves_units and action.units:
        reject(f"{action.kind.value} does not move units; units must be 0",
               "units_not_applicable")
    if action.kind.is_communication:
        if not hospital:
            reject("hospital communication must name the hospital", "hospital_required")
        if channel not in CHANNELS:
            known = ", ".join(sorted(CHANNELS))
            reject(f"channel {action.channel!r} is not one of {known}", "unknown_channel")
    elif hospital or channel or action.acknowledged:
        reject("only hospital communication carries hospital/channel/acknowledged",
               "communication_fields_not_applicable")
    return validation.cleaned_record(
        action, action_id=validation.require_identifier,
        assessment_id=validation.require_identifier,
        actor=validation.require_text, hospital_name=hospital, channel=channel)


def substitute_groups(component_type: blood.ComponentType,
                      blood_group: blood.BloodGroup) -> tuple[blood.BloodGroup, ...]:
    """Compatible donor groups besides the cell's own, in group order.

    A shortage plan that only appeals for the exact group misses
    stock already on the shelf: an A+ red-cell cell can draw on
    O-, O+, and A- units, while an O- cell has no substitute at
    all, which is exactly why its cover is guarded hardest.
    """
    return tuple(group for group in blood.compatible_donor_groups(blood_group, component_type)
                 if group is not blood_group)


def projected_units(record: ShortageAssessment, days: Fraction) -> Fraction:
    """Exact units left after ``days`` at daily use, before arrivals.

    Negative is a real answer -- the shortfall by that horizon --
    never clamped to zero, because a plan covering a 10-unit hole
    differs from one covering a 1-unit hole.
    """
    validation.require_exact_in_band(days, "projection_days", (Fraction(0), Fraction(366)))
    return Fraction(record.available_units) - record.daily_use * days


def cover_after_delivery(record: ShortageAssessment,
                         added_units: int) -> Fraction | None:
    """Exact cover if ``added_units`` arrive before the next assessment."""
    validation.require_int_range(added_units, "added_units", minimum=0,
                      maximum=MAX_ACTION_UNITS)
    return cover_days(record.available_units + added_units, record.daily_use)


def level_after_delivery(record: ShortageAssessment,
                         added_units: int) -> AlertLevel:
    """Level the next assessment would record after a delivery.

    Hysteresis applies against the current level, so a delivery
    taking a red cell to raw green still records amber; the
    playbook can promise hospitals a step down, never a jump.
    """
    return effective_level(record.component_type,
                           cover_after_delivery(record, added_units), record.level)


@dataclass(frozen=True)
class TransferOffer:
    """Units one donor site can send without leaving green itself."""

    site_name: str
    blood_group: blood.BloodGroup
    units: int
    surplus_above_green: int


@dataclass(frozen=True)
class TransferPlan:
    """How inter-site transfers would close a cell's green gap."""

    needed_units: int
    offers: tuple[TransferOffer, ...]
    offered_units: int
    remaining_gap: int
    resulting_level: AlertLevel

    @property
    def closes_gap(self) -> bool:
        return self.remaining_gap == 0


def plan_transfer(recipient: CellStanding,
                  donors: tuple[CellStanding, ...]) -> TransferPlan:
    """Allocate donor surplus to ``recipient``'s units-to-green gap.

    A donor may only send its surplus above its own green floor,
    so helping never pushes the donor into amber; exact-group and
    compatible substitute cells both count, other components are a
    recording error, and the recipient's own site never donates to
    itself. Largest surplus first, site name breaking ties, so the
    plan is reproducible and asks the fewest sites.
    """
    record = recipient.record
    eligible: list[CellStanding] = []
    for donor in donors:
        if donor.record.component_type is not record.component_type:
            reject("transfer donors must hold the same component type",
                   "transfer_component_mismatch")
        if donor.record.site_name == record.site_name:
            continue
        if donor.record.blood_group not in (record.blood_group, *recipient.substitutes):
            continue
        if donor.surplus_above_green > 0:
            eligible.append(donor)
    eligible.sort(key=lambda donor: (-donor.surplus_above_green,
                                     donor.record.site_name,
                                     donor.record.blood_group.value))
    offers: list[TransferOffer] = []
    remaining = recipient.units_to_green
    for donor in eligible:
        if remaining == 0:
            break
        units = min(donor.surplus_above_green, remaining)
        offers.append(TransferOffer(
            site_name=donor.record.site_name,
            blood_group=donor.record.blood_group, units=units,
            surplus_above_green=donor.surplus_above_green))
        remaining -= units
    offered = recipient.units_to_green - remaining
    return TransferPlan(
        needed_units=recipient.units_to_green, offers=tuple(offers),
        offered_units=offered, remaining_gap=remaining,
        resulting_level=level_after_delivery(record, offered))
