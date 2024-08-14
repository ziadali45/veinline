"""Allocation: choosing units for an order line and reserving them.

Selection policy, in order: only available, unexpired, group-compatible
units that meet the line's antigen/processing requirements are
eligible; exact-group units are taken before compatible substitutes
(so scarce universal stock is not spent where the patient's own group
would do); within each of those tiers, first-expiry-first-out. Every
substitute taken is recorded on its allocation, never silent.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.orders import OrderLine, Urgency, normalise_antigens
from veinline.timeutil import require_aware
from veinline.validation import parse_enum, require_identifier, require_text


class AllocationStatus(Enum):
    RESERVED = "reserved"
    ISSUED = "issued"
    RELEASED = "released"
    EXPIRED = "expired"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> AllocationStatus:
        return parse_enum(cls, text, field="allocation_status")

    @property
    def is_active_reservation(self) -> bool:
        return self is AllocationStatus.RESERVED


@dataclass(frozen=True)
class Allocation:
    allocation_id: str
    line_id: str
    order_id: str
    unit_id: str
    status: AllocationStatus
    exact_group: bool
    allocated_at: datetime
    reservation_expires_at: datetime
    allocated_by: str
    released_at: datetime | None = None
    release_reason: str = ""
    notes: str = ""


@dataclass(frozen=True)
class UnitAntigenResult:
    """One antigen typing result for one unit (negative = antigen absent)."""

    unit_id: str
    antigen: str
    negative: bool
    tested_at: datetime
    tested_by: str


def validate_antigen_result(result: UnitAntigenResult) -> UnitAntigenResult:
    require_aware(result.tested_at)
    (antigen,) = normalise_antigens((result.antigen,))
    return replace(
        result,
        unit_id=require_identifier(result.unit_id, "unit_id"),
        antigen=antigen,
        tested_by=require_text(result.tested_by, "tested_by"),
    )


@dataclass(frozen=True)
class CandidateUnit:
    """The selection view of an available unit and its typing facts."""

    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    expires_at: datetime
    irradiated: bool = False
    washed: bool = False
    antigen_negative: frozenset[str] = frozenset()
    # Set by choose_units on the units it returns, so a substitute is
    # visible on the selection itself rather than recomputed later.
    exact_for_line: bool = False


def candidate_refusal(candidate: CandidateUnit, line: OrderLine, *, at: datetime) -> str | None:
    """Why this unit cannot serve this line, or None when it can."""
    require_aware(at)
    checks = (
        (candidate.component_type is not line.component_type, "component_mismatch"),
        (candidate.expires_at <= at, "component_expired"),
        (
            not compatible(candidate.blood_group, line.patient_group, line.component_type),
            "group_incompatible",
        ),
        (
            not set(line.required_antigens) <= candidate.antigen_negative,
            "antigen_requirement_unmet",
        ),
        (line.irradiated_required and not candidate.irradiated, "irradiation_requirement_unmet"),
        (line.washed_required and not candidate.washed, "washing_requirement_unmet"),
    )
    return next((code for failed, code in checks if failed), None)


def rank_candidates(
    candidates: tuple[CandidateUnit, ...], line: OrderLine, *, at: datetime
) -> tuple[CandidateUnit, ...]:
    """Eligible units in taking order: exact group, then FEFO."""

    def taking_order(candidate: CandidateUnit) -> tuple[int, datetime, str]:
        exact_tier = 0 if candidate.blood_group is line.patient_group else 1
        return (exact_tier, candidate.expires_at, candidate.unit_id)

    eligible = [c for c in candidates if candidate_refusal(c, line, at=at) is None]
    return tuple(sorted(eligible, key=taking_order))


@dataclass(frozen=True)
class Selection:
    chosen: tuple[CandidateUnit, ...]
    requested: int

    @property
    def shortfall(self) -> int:
        return self.requested - len(self.chosen)

    @property
    def complete(self) -> bool:
        return self.shortfall == 0

    @property
    def substitutes(self) -> int:
        return sum(1 for unit in self.chosen if not unit.exact_for_line)


def choose_units(
    candidates: tuple[CandidateUnit, ...],
    line: OrderLine,
    *,
    quantity: int,
    at: datetime,
) -> Selection:
    """Take up to ``quantity`` units; a shortfall is reported, not hidden."""
    ranked = rank_candidates(candidates, line, at=at)
    chosen = tuple(
        replace(candidate, exact_for_line=candidate.blood_group is line.patient_group)
        for candidate in ranked[:quantity]
    )
    return Selection(chosen=chosen, requested=quantity)


def reservation_expiry(urgency: Urgency, allocated_at: datetime) -> datetime:
    require_aware(allocated_at)
    return allocated_at + timedelta(hours=urgency.reservation_hours)
