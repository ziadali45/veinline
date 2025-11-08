"""Factories for rostering tests: one feasible week by default."""

from __future__ import annotations

from datetime import date, datetime, timezone

from veinline import rostering
from veinline.competency import StaffMember, StandingStatus

MONDAY = date(2026, 12, 28)


def moment(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


def _merged(defaults: dict[str, object], overrides: dict[str, object]) -> dict[str, object]:
    return {**defaults, **overrides}


def make_roster(**overrides: object) -> rostering.Roster:
    roster_values = _merged({
        "roster_id": "ROS-1", "name": "Testing bench week", "starts_on": MONDAY,
        "ends_on": date(2027, 1, 3), "rules": rostering.WorkingTimeRules(),
        "actor": "planner-1", "created_at": moment(24, 9, 30)}, overrides)
    return rostering.Roster(**roster_values)  # type: ignore[arg-type]


def make_shift(shift_id: str = "DAY-1", start: datetime | None = None,
               end: datetime | None = None) -> rostering.RosterShift:
    return rostering.RosterShift("ROS-1", shift_id, start or moment(28, 7), end or moment(28, 19))


def make_bundle(**overrides: object) -> rostering.RosterBundle:
    bundle_values = _merged({
        "roster": make_roster(), "shifts": (make_shift(),),
        "requirements": (rostering.ShiftRequirement("ROS-1", "DAY-1", "COMP-TEST", 1),),
        "availability": (rostering.StaffAvailability("ROS-1", "STF-1", moment(28, 0),
                                           moment(29, 0)),),
        "assignments": (rostering.RosterAssignment("ROS-1", "DAY-1", "ROS-1-A001",
                                         "STF-1", "COMP-TEST"),)}, overrides)
    return rostering.RosterBundle(**bundle_values)  # type: ignore[arg-type]


def make_short_bundle() -> rostering.RosterBundle:
    """One bench hand where the shift requires two."""
    return make_bundle(requirements=(
        rostering.ShiftRequirement("ROS-1", "DAY-1", "COMP-TEST", 2),))


def make_staff_map(*staff_ids: str, inactive: str = "") -> dict[str, StaffMember]:
    ids = staff_ids or ("STF-1",)
    return {item: StaffMember(item, f"op-{item.lower()}", f"Person {item}",
                              active=item != inactive) for item in ids}


def competent_standings(
    bundle: rostering.RosterBundle,
) -> dict[tuple[str, str, str], StandingStatus]:
    return {(item.staff_id, item.competency_id, item.shift_id):
            StandingStatus.COMPETENT for item in bundle.assignments}
