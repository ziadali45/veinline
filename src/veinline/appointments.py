"""Donor appointments and collection-session planning.

A session plan states the chairs and staff rostered for one site
window; capacity is exact integer arithmetic over that window, never
an estimate typed in by hand. Each donation kind occupies a chair, a
nurse, and a screener for a published number of minutes, so the
binding resource (chairs, nurses, or screeners) is whichever runs out
first. Bookings consume exact fractional places against the
whole-blood baseline, which lets a platelet appointment (twice the
chair time) and a plasma appointment (four thirds) share one limit.
Overbooking is a stated percentage of baseline places, floored, so
the number of extra places is reproducible by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.donations import DonationType
from veinline.failures import reject
from veinline.timeutil import require_all_aware, require_ordered
from veinline.validation import require_identifier, require_int_range, require_text

MAX_CHAIRS = 60
MAX_NURSES = 60
MAX_SCREENERS = 30
MAX_MEDICAL_OFFICERS = 20
CHAIRS_PER_MEDICAL_OFFICER = 8
BASELINE_CHAIR_MINUTES = 45
MIN_WINDOW_MINUTES = 30
MAX_WINDOW_MINUTES = 960
MAX_OVERBOOK_PERCENT = 50


@dataclass(frozen=True)
class KindPolicy:
    """Resource minutes and booking interval for one donation kind."""

    chair_minutes: int
    nurse_minutes: int
    screener_minutes: int
    interval_days: int


KIND_POLICIES: dict[DonationType, KindPolicy] = {
    DonationType.WHOLE_BLOOD: KindPolicy(45, 20, 10, 84),
    DonationType.DOUBLE_RED_CELLS: KindPolicy(60, 25, 10, 84),
    DonationType.PLATELET_APHERESIS: KindPolicy(90, 30, 10, 14),
    # Plasma spacing is a booking rule (28 days between plasma
    # appointments), distinct from the collection interval table.
    DonationType.PLASMA_APHERESIS: KindPolicy(60, 25, 10, 28),
}


def kind_policy(kind: DonationType) -> KindPolicy:
    return KIND_POLICIES[kind]


def place_weight(kind: DonationType) -> Fraction:
    """Baseline places one appointment consumes, as an exact fraction."""
    return Fraction(kind_policy(kind).chair_minutes, BASELINE_CHAIR_MINUTES)


@dataclass(frozen=True)
class SessionPlan:
    """One planned appointment session, mirroring its stored row."""

    plan_id: str
    site_name: str
    session_date: date
    starts_at: datetime
    ends_at: datetime
    chairs: int
    nurses: int
    screeners: int
    medical_officers: int
    slot_minutes: int
    overbook_percent: int
    actor: str
    notes: str = ""

    @property
    def window_minutes(self) -> int:
        return int((self.ends_at - self.starts_at).total_seconds()) // 60

    @property
    def effective_chairs(self) -> int:
        """Chairs a medical officer can supervise, capped by chairs."""
        return min(self.chairs, self.medical_officers * CHAIRS_PER_MEDICAL_OFFICER)


def validate_session_plan(plan: SessionPlan) -> SessionPlan:
    """Normalise a plan, refusing staffing that cannot run a session."""
    plan_id = require_identifier(plan.plan_id, "plan_id")
    site_name = require_text(plan.site_name, "site_name")
    actor = require_text(plan.actor, "actor")
    require_int_range(plan.chairs, "chairs", minimum=1, maximum=MAX_CHAIRS)
    require_int_range(plan.nurses, "nurses", minimum=1, maximum=MAX_NURSES)
    require_int_range(plan.screeners, "screeners", minimum=1, maximum=MAX_SCREENERS)
    require_int_range(plan.medical_officers, "medical_officers",
                      minimum=1, maximum=MAX_MEDICAL_OFFICERS)
    require_int_range(plan.slot_minutes, "slot_minutes", minimum=5, maximum=60)
    require_int_range(plan.overbook_percent, "overbook_percent",
                      minimum=0, maximum=MAX_OVERBOOK_PERCENT)
    require_all_aware(plan.starts_at, plan.ends_at,
                      message="session plan times must carry a timezone")
    require_ordered(plan.starts_at, plan.ends_at,
                    start_field="starts_at", end_field="ends_at")
    if plan.starts_at.second or plan.ends_at.second or plan.starts_at.microsecond \
            or plan.ends_at.microsecond:
        reject("session plan times must be whole minutes", "plan_time_not_whole_minute")
    if plan.session_date != plan.starts_at.date():
        reject(f"session_date {plan.session_date} != starts_at date "
               f"{plan.starts_at.date()}", "session_date_mismatch")
    require_int_range(plan.window_minutes, "window_minutes",
                      minimum=MIN_WINDOW_MINUTES, maximum=MAX_WINDOW_MINUTES)
    if plan.slot_minutes > plan.window_minutes:
        reject("slot length exceeds the session window", "slot_exceeds_window")
    if plan.screeners * plan.slot_minutes < kind_policy(DonationType.WHOLE_BLOOD).screener_minutes:
        reject("screeners cannot clear one donor per slot", "screening_throughput_zero")
    return replace(plan, plan_id=plan_id, site_name=site_name, actor=actor,
                   notes=plan.notes.strip())


@dataclass(frozen=True)
class CapacityBreakdown:
    """Exact places per resource for one kind in one session window."""

    kind: DonationType
    window_minutes: int
    effective_chairs: int
    chair_places: int
    nurse_places: int
    screener_places: int
    capacity: int
    binding_resource: str


def session_capacity(plan: SessionPlan, kind: DonationType) -> CapacityBreakdown:
    """Places the window supports for ``kind``; the minimum binds.

    Ties name the earlier resource in chair, nurse, screener order,
    so the reported bottleneck is stable for a given roster.
    """
    policy = kind_policy(kind)
    window = plan.window_minutes
    chair_places = plan.effective_chairs * window // policy.chair_minutes
    nurse_places = plan.nurses * window // policy.nurse_minutes
    screener_places = plan.screeners * window // policy.screener_minutes
    places = (("chairs", chair_places), ("nurses", nurse_places),
              ("screeners", screener_places))
    binding, capacity = min(places, key=lambda item: item[1])
    return CapacityBreakdown(kind=kind, window_minutes=window,
                             effective_chairs=plan.effective_chairs,
                             chair_places=chair_places, nurse_places=nurse_places,
                             screener_places=screener_places, capacity=capacity,
                             binding_resource=binding)


def capacity_places(plan: SessionPlan) -> int:
    """Baseline (whole-blood) places bookings are weighted against."""
    return session_capacity(plan, DonationType.WHOLE_BLOOD).capacity


def overbook_places(plan: SessionPlan) -> int:
    """Extra places the overbooking policy allows, floored exactly."""
    return capacity_places(plan) * plan.overbook_percent // 100


def booking_limit_places(plan: SessionPlan) -> int:
    """Weighted places that may be confirmed, overbooking included."""
    return capacity_places(plan) + overbook_places(plan)


def slot_starts(plan: SessionPlan) -> tuple[datetime, ...]:
    """Appointment start grid: every ``slot_minutes`` inside the window."""
    starts: list[datetime] = []
    moment = plan.starts_at
    while moment < plan.ends_at:
        starts.append(moment)
        moment += timedelta(minutes=plan.slot_minutes)
    return tuple(starts)


def slot_capacity(plan: SessionPlan) -> int:
    """Starts allowed per slot: chairs, and screeners clearing intake."""
    screening = plan.screeners * plan.slot_minutes // 10
    return min(plan.effective_chairs, screening)
