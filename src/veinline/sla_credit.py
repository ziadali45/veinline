"""Service credits: what a breached SLA month earns back.

Each breach kind earns its percent of the monthly fee in exact minor
units; the cap percent bounds the total. Split out of ``sla``, which
re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass

from veinline.billing import percent_of
from veinline.sla_definition import CreditAmount, SlaDefinition


@dataclass(frozen=True)
class CreditLine:
    """One breach kind's earned credit before the cap applies."""

    breach_code: str
    percent: int
    amount_minor: int


@dataclass(frozen=True)
class CreditBreakdown(CreditAmount):
    """How a month's service credit was earned and bounded."""

    lines: tuple[CreditLine, ...]
    earned_minor: int
    cap_minor: int

    @property
    def capped(self) -> bool:
        return self.earned_minor > self.cap_minor


def credit_breakdown(definition: SlaDefinition,
                     breach_codes: tuple[str, ...]) -> CreditBreakdown:
    """Itemised service credit in exact minor units per breach kind.

    Each breach kind earns its percent of the monthly fee (round
    half up once per kind, the billing area's one rounding rule);
    the cap percent of the fee bounds the total, so a catastrophic
    month cannot credit more than the contract agreed. The lines
    stay itemised so a hospital can see which promise cost what,
    even when the cap then trims the total.
    """
    percents = {"fill_rate_breach": definition.fill_credit_percent,
                "on_time_breach": definition.on_time_credit_percent,
                "emergency_delivery_breach": definition.emergency_credit_percent}
    lines = tuple(CreditLine(code, percents[code],
                             percent_of(definition.monthly_fee_minor, percents[code]))
                  for code in breach_codes if code in percents)
    earned = sum(line.amount_minor for line in lines)
    cap = percent_of(definition.monthly_fee_minor, definition.credit_cap_percent)
    return CreditBreakdown(lines, earned, cap, credit_minor=min(earned, cap))


def credit_for(definition: SlaDefinition, breach_codes: tuple[str, ...]) -> int:
    """Total service credit; see ``credit_breakdown`` for the lines."""
    return credit_breakdown(definition, breach_codes).credit_minor
