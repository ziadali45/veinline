"""Shared site-evaluation fixtures, hand-checked.

Riverside Hall: access 30/40 = 3/4, space 180/200 = 9/10, power
45/50 with backup = 9/10, parking 36/40 = 9/10, catchment
80000/100000 = 4/5. Overall 1/4*3/4 + 1/5*9/10 + 1/5*9/10
+ 1/10*9/10 + 1/4*4/5 = 67/80, weakest access at 3/4.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline.site_eval import SiteEvaluation, SiteKind, VenueMeasures

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_measures(**changes: object) -> VenueMeasures:
    measures = VenueMeasures(
        access_minutes=40, target_access_minutes=30, space_sqm=180,
        required_space_sqm=200, available_power_kw=45, required_power_kw=50,
        backup_power=True, parking_spaces=36, required_parking_spaces=40,
        catchment_population=80_000, target_catchment_population=100_000,
        donation_stations=10)
    return replace(measures, **changes)  # type: ignore[arg-type]


def make_evaluation(evaluation_id: str = "SE-1", **changes: object) -> SiteEvaluation:
    """Riverside history: 12 sessions, 720 attendees, 600 donations,
    540 usable, 900000 minor -- 50 donations/session, 1500/donation."""
    evaluation = SiteEvaluation(
        evaluation_id=evaluation_id, site_id="SITE-A", site_name="Riverside Hall",
        kind=SiteKind.ESTABLISHED, measures=make_measures(), sessions_held=12,
        attendees=720, donations=600, usable_units=540, total_cost_minor=900_000,
        sessions_per_year=48, target_donations_per_session=45,
        max_cost_per_donation_minor=1_600, min_overall_score=Fraction(3, 5),
        recorded_at=AT, actor="ops-1")
    return replace(evaluation, **changes)  # type: ignore[arg-type]


def _preset(evaluation_id: str, measure_changes: dict[str, object],
            history: dict[str, object], changes: dict[str, object]) -> SiteEvaluation:
    base: dict[str, object] = {"measures": make_measures(**measure_changes), **history}
    return make_evaluation(evaluation_id, **{**base, **changes})


def make_relocate_evaluation(evaluation_id: str = "SE-1",
                             **changes: object) -> SiteEvaluation:
    """Access 1/2, parking 1/2, overall 137/200, yield 30/45,
    cost 2000/donation over the 1600 ceiling: relocate."""
    return _preset(evaluation_id, {"access_minutes": 60, "space_sqm": 160, "available_power_kw": 50,
                    "parking_spaces": 20, "catchment_population": 60_000},
                   {"sessions_held": 10, "attendees": 400, "donations": 300,
                    "usable_units": 270, "total_cost_minor": 600_000}, changes)


def make_drop_evaluation(evaluation_id: str = "SE-1",
                         **changes: object) -> SiteEvaluation:
    """Power 1/5, space 2/5, overall 91/300, yield 10/45,
    cost 5000/donation: drop on five hard rules."""
    return _preset(evaluation_id, {"access_minutes": 90, "space_sqm": 80, "available_power_kw": 20,
                    "backup_power": False, "parking_spaces": 10,
                    "catchment_population": 30_000},
                   {"sessions_held": 8, "attendees": 160, "donations": 80,
                    "usable_units": 64, "total_cost_minor": 400_000}, changes)
