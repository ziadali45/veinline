"""Shared site-evaluation fixtures, hand-checked.

Riverside Hall: access 30/40 = 3/4, space 180/200 = 9/10, power
45/50 with backup = 9/10, parking 36/40 = 9/10, catchment
80000/100000 = 4/5. Overall 1/4*3/4 + 1/5*9/10 + 1/5*9/10
+ 1/10*9/10 + 1/4*4/5 = 67/80, weakest access at 3/4.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from veinline.site_eval import VenueMeasures

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_measures(**changes: object) -> VenueMeasures:
    measures = VenueMeasures(
        access_minutes=40, target_access_minutes=30, space_sqm=180,
        required_space_sqm=200, available_power_kw=45, required_power_kw=50,
        backup_power=True, parking_spaces=36, required_parking_spaces=40,
        catchment_population=80_000, target_catchment_population=100_000,
        donation_stations=10)
    return replace(measures, **changes)  # type: ignore[arg-type]
