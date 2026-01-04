"""Hospital service level agreements: targets, measurement, credits.

An SLA is the service promise attached to a hospital's billing
contract: how fast an order of each urgency must be completely
issued, what fraction of requested units must be filled, and what
fraction of orders must land inside their delivery window. Rates
are exact ``Fraction`` values and money is integer minor units, so
a breach verdict and its service credit are reproducible to the
unit and the penny -- never a float rounding away from the target.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.billing import percent_of, require_minor_units
from veinline.errors import VeinlineError
from veinline.failures import reject
from veinline.orders import Urgency
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range

# Delivery windows are whole minutes. The floors stop a promise no
# transport run could keep; the ceilings stop a window so wide the
# urgency label means nothing (routine caps at seven days).
MIN_DELIVERY_MINUTES = {Urgency.EMERGENCY: 15, Urgency.URGENT: 30, Urgency.ROUTINE: 60}
MAX_DELIVERY_MINUTES = {Urgency.EMERGENCY: 1440, Urgency.URGENT: 4320,
                        Urgency.ROUTINE: 10080}
MAX_CREDIT_PERCENT = 100
MAX_PERIOD_DAYS = 366


def _require_rate(value: Fraction, field: str) -> Fraction:
    """A target rate: an exact fraction in (0, 1], never a float."""
    if not isinstance(value, Fraction):
        reject(f"{field} must be an exact fraction, got {value!r}", f"invalid_{field}")
    if value <= 0 or value > 1:
        reject(f"{field} {value} outside (0, 1]", f"{field}_out_of_range")
    return value


def _require_percent(value: int, field: str) -> int:
    if type(value) is not int:
        reject(f"{field} must be a whole percent, got {value!r}", f"invalid_{field}")
    return require_int_range(value, field, minimum=0, maximum=MAX_CREDIT_PERCENT)


@dataclass(frozen=True)
class SlaDefinition(Noted):
    """One hospital's service promise under one billing contract.

    Delivery minutes are per urgency because an emergency order and
    a routine top-up are different promises; a single blended window
    would let routine speed hide emergency lateness. The monthly
    fee is the credit base: each breach kind earns its percent of
    the fee, and the cap percent bounds the month's total credit.
    """

    sla_id: str
    hospital_id: str
    contract_id: str
    effective_from: date
    effective_to: date | None
    emergency_minutes: int
    urgent_minutes: int
    routine_minutes: int
    fill_rate_target: Fraction
    on_time_target: Fraction
    monthly_fee_minor: int
    fill_credit_percent: int
    on_time_credit_percent: int
    emergency_credit_percent: int
    credit_cap_percent: int
    actor: str

    def delivery_minutes(self, urgency: Urgency) -> int:
        return {Urgency.EMERGENCY: self.emergency_minutes,
                Urgency.URGENT: self.urgent_minutes,
                Urgency.ROUTINE: self.routine_minutes}[urgency]

    def deadline(self, urgency: Urgency, placed_at: datetime) -> datetime:
        """The instant an order of ``urgency`` must be complete by."""
        require_aware(placed_at)
        return placed_at + timedelta(minutes=self.delivery_minutes(urgency))

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day <= self.effective_to)

    def covers_period(self, period_start: date, period_end: date) -> bool:
        """Whether the promise spans a whole measurement period."""
        return self.covers(period_start) and self.covers(period_end)

    def overlaps(self, start: date, end: date | None) -> bool:
        """Whether this span shares a day with ``start``..``end``."""
        starts_before_end = end is None or self.effective_from <= end
        ends_after_start = self.effective_to is None or self.effective_to >= start
        return starts_before_end and ends_after_start


def validate_definition(definition: SlaDefinition) -> SlaDefinition:
    if definition.effective_to is not None and definition.effective_to < definition.effective_from:
        reject("sla effective_to is before effective_from", "sla_end_before_start")
    windows = {urgency: definition.delivery_minutes(urgency) for urgency in Urgency}
    for urgency, minutes in windows.items():
        field = f"{urgency.value}_minutes"
        if type(minutes) is not int:
            reject(f"{field} must be whole minutes, got {minutes!r}", f"invalid_{field}")
        require_int_range(minutes, field, minimum=MIN_DELIVERY_MINUTES[urgency],
                          maximum=MAX_DELIVERY_MINUTES[urgency])
    if not (windows[Urgency.EMERGENCY] <= windows[Urgency.URGENT]
            <= windows[Urgency.ROUTINE]):
        reject("delivery windows must not shrink as urgency falls",
               "sla_windows_out_of_order")
    return replace(
        definition, sla_id=require_identifier(definition.sla_id, "sla_id"),
        hospital_id=require_identifier(definition.hospital_id, "hospital_id"),
        contract_id=require_identifier(definition.contract_id, "contract_id"),
        fill_rate_target=_require_rate(definition.fill_rate_target, "fill_rate_target"),
        on_time_target=_require_rate(definition.on_time_target, "on_time_target"),
        monthly_fee_minor=require_minor_units(definition.monthly_fee_minor,
                                              "monthly_fee_minor"),
        fill_credit_percent=_require_percent(definition.fill_credit_percent,
                                             "fill_credit_percent"),
        on_time_credit_percent=_require_percent(definition.on_time_credit_percent,
                                                "on_time_credit_percent"),
        emergency_credit_percent=_require_percent(definition.emergency_credit_percent,
                                                  "emergency_credit_percent"),
        credit_cap_percent=_require_percent(definition.credit_cap_percent,
                                            "credit_cap_percent"),
        actor=definition.actor.strip(), notes=definition.notes.strip())


class SlaStatus(ParseableEnum):
    COMPLIANT = "compliant"
    BREACHED = "breached"
    NO_ACTIVITY = "no_activity"


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """First and last calendar day of a month, leap years included."""
    require_int_range(year, "year", minimum=2000, maximum=2100)
    require_int_range(month, "month", minimum=1, maximum=12)
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def parse_month(text: str) -> tuple[date, date]:
    """``YYYY-MM`` as its month bounds; anything else is refused."""
    year_text, dash, month_text = text.strip().partition("-")
    if not dash or not (year_text.isdigit() and month_text.isdigit()):
        reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")
    try:
        return month_bounds(int(year_text), int(month_text))
    except (ValueError, VeinlineError):
        reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")


def validate_period(definition: SlaDefinition, period_start: date,
                    period_end: date) -> None:
    """A measurement period: ordered, bounded, inside the promise."""
    if period_end < period_start:
        reject("measurement period_end is before period_start", "sla_period_inverted")
    if (period_end - period_start).days + 1 > MAX_PERIOD_DAYS:
        reject(f"measurement period exceeds {MAX_PERIOD_DAYS} days", "sla_period_too_long")
    if not definition.covers_period(period_start, period_end):
        reject(f"sla {definition.sla_id} does not cover "
               f"{period_start.isoformat()}..{period_end.isoformat()}",
               "sla_period_outside_definition")


def credit_for(definition: SlaDefinition, breach_codes: tuple[str, ...]) -> int:
    """Service credit in exact minor units for a set of breaches.

    Each breach kind earns its percent of the monthly fee (round
    half up once per kind, the billing area's one rounding rule);
    the cap percent of the fee bounds the total, so a catastrophic
    month cannot credit more than the contract agreed.
    """
    percents = {"fill_rate_breach": definition.fill_credit_percent,
                "on_time_breach": definition.on_time_credit_percent,
                "emergency_delivery_breach": definition.emergency_credit_percent}
    earned = sum(percent_of(definition.monthly_fee_minor, percents[code])
                 for code in breach_codes if code in percents)
    cap = percent_of(definition.monthly_fee_minor, definition.credit_cap_percent)
    return min(earned, cap)
