"""Factories for remote fridge issue tests: an at-par fridge by default."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.remote_issue import FridgeStock, RemoteIssue

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_stock(**overrides: object) -> FridgeStock:
    stock = FridgeStock(
        stock_id="RS-1", fridge_id="FRIDGE-THEATRE", site_name="Theatre fridge",
        component_type=ComponentType.RED_CELLS,
        o_neg_on_hand=4, o_neg_par=4, o_pos_on_hand=6, o_pos_par=6,
        a_neg_on_hand=2, a_neg_par=2, a_pos_on_hand=6, a_pos_par=6,
        expiring_within_48h=1, units_received=100, expired_wasted=2,
        temperature_wasted=1, damaged_wasted=1,
        current_temperature_celsius=Fraction(4), min_temperature_celsius=Fraction(3),
        max_temperature_celsius=Fraction(5), minutes_out_of_band=0,
        longest_excursion_minutes=0, readings_expected=48, readings_recorded=48,
        alarm_acknowledged=True, expected_daily_use=Fraction(3, 2),
        recorded_at=AT, recorded_by="nurse-1")
    return replace(stock, **overrides)  # type: ignore[arg-type]


def make_issue(**overrides: object) -> RemoteIssue:
    issue = RemoteIssue(
        issue_id="RI-1", stock_id="RS-1", patient_ref="PAT-1",
        patient_group=BloodGroup.A_POS, units_requested=2,
        antibody_screen_negative=True, patient_group_confirmed=True,
        historical_antibody=False, sample_age_minutes=600,
        shortest_unit_expiry_hours=96, emergency_override=False,
        issued_at=AT, actor="nurse-1")
    return replace(issue, **overrides)  # type: ignore[arg-type]
