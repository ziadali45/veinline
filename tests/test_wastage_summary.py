"""Wastage summary, Pareto, and expiry-risk queries, exact throughout."""

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import ACTOR
from veinline.blood import BloodGroup, ComponentType
from veinline.store import Store
from veinline.wastage import ExpiryRiskBand, TargetBand, WastageReason
from veinline.wastage_store import WastageStore
from wastage_helpers import NOW, make_location, seed_issued_unit, seed_wastage_unit

DEC = (date(2026, 12, 1), date(2026, 12, 31))


def at(day: int) -> datetime:
    return datetime(2026, 12, day, 10, tzinfo=timezone.utc)


@pytest.fixture()
def seeded(store: Store) -> Store:
    make_location(store, "FRIDGE-1")
    make_location(store, "FRIDGE-2")
    for index in range(18):
        seed_issued_unit(store, f"U-ISS-{index}", issued_at=at(10))
    for index in range(9):
        seed_issued_unit(store, f"U-PLT-ISS-{index}", issued_at=at(11),
                         component_type="platelets", blood_group="A+",
                         placed_at="FRIDGE-2")
    wastage = WastageStore(store)
    seed_wastage_unit(store, "U-EXP", expires_in_days=-13, collected_days_ago=20)
    wastage.record("W-EXP", "U-EXP", WastageReason.EXPIRED, wasted_at=at(12),
                   actor=ACTOR)
    seed_wastage_unit(store, "U-BRK", collected_days_ago=20)
    wastage.record("W-BRK", "U-BRK", WastageReason.BROKEN, wasted_at=at(12),
                   actor=ACTOR)
    seed_wastage_unit(store, "U-PLT", component_type="platelets", blood_group="A+",
                      location_id="FRIDGE-2", collected_days_ago=20)
    wastage.record("W-PLT", "U-PLT", WastageReason.CLINICAL_DISCARD,
                   wasted_at=at(13), actor=ACTOR)
    return store


def test_summary_rates_by_component_group_site_period(seeded: Store) -> None:
    summary = WastageStore(seeded).summary(*DEC)
    assert (summary.overall.wasted, summary.overall.issued) == (3, 27)
    assert summary.overall.rate == Fraction(1, 10)
    assert summary.total_cost_minor == 65_000
    assert summary.avoidable_share == Fraction(2, 3)
    by_component = {row.cell.key: row for row in summary.by_component}
    assert set(by_component) == {c.value for c in ComponentType}
    red = by_component["red_cells"]
    assert red.cell.rate == Fraction(1, 10)  # 2 wasted of 20 resolved
    assert red.assessment.band is TargetBand.BREACH
    assert red.assessment.excess == Fraction(1, 20)
    platelets = by_component["platelets"]
    assert platelets.cell.rate == Fraction(1, 10)
    assert platelets.assessment.band is TargetBand.WARNING
    assert by_component["plasma"].assessment.band is TargetBand.NO_DATA
    assert [row.cell.key for row in summary.breaches] == ["red_cells"]
    assert [row.cell.key for row in summary.warnings] == ["platelets"]
    groups = {cell.key: cell for cell in summary.by_group}
    assert groups["O-"].rate == Fraction(1, 10)
    assert groups["A+"].rate == Fraction(1, 10)
    sites = {cell.key: cell for cell in summary.by_site}
    assert sites["FRIDGE-1"].rate == Fraction(1, 10)  # issued via last placement
    assert sites["FRIDGE-2"].rate == Fraction(1, 10)
    assert [(cell.key, cell.rate) for cell in summary.by_period] == [
        ("2026-12", Fraction(1, 10))]


def test_summary_component_filter_and_empty_period(seeded: Store) -> None:
    wastage = WastageStore(seeded)
    filtered = wastage.summary(*DEC, component_type=ComponentType.PLATELETS,
                               blood_group=BloodGroup.A_POS)
    assert [row.cell.key for row in filtered.by_component] == ["platelets"]
    assert filtered.overall.rate == Fraction(1, 10)
    empty = wastage.summary(date(2026, 1, 1), date(2026, 1, 31))
    assert empty.overall.rate is None and empty.by_group == ()
    assert empty.avoidable_share is None and empty.total_cost_minor == 0
    assert all(row.assessment.band is TargetBand.NO_DATA
               for row in empty.by_component)


def test_pareto_store_ranking_and_vital_few(seeded: Store) -> None:
    pareto = WastageStore(seeded).pareto(*DEC)
    assert [row.reason.value for row in pareto.rows] == [
        "broken", "clinical_discard", "expired"]  # tie broken by name
    assert [row.share for row in pareto.rows] == [Fraction(1, 3)] * 3
    assert pareto.rows[-1].cumulative_share == Fraction(1)
    assert len(pareto.vital) == 3  # 2/3 never reaches the 4/5 line
    assert pareto.total_units == 3 and pareto.total_cost_minor == 65_000
    assert pareto.avoidable_share == Fraction(2, 3)
    platelet = WastageStore(seeded).pareto(*DEC, component_type=ComponentType.PLATELETS)
    assert [row.reason for row in platelet.rows] == [WastageReason.CLINICAL_DISCARD]
    assert platelet.rows[0].cost_share == Fraction(1)


def test_expiry_risk_against_forecast_demand(store: Store) -> None:
    make_location(store)
    # Seven platelet issues inside the last complete week forecast
    # exactly one a day; four units expiring in two days waste two.
    for index in range(7):
        seed_issued_unit(store, f"U-HIST-{index}",
                         issued_at=datetime(2026, 12, 20, 10, tzinfo=timezone.utc),
                         component_type="platelets", blood_group="O-")
    for index in range(4):
        seed_wastage_unit(store, f"U-SOON-{index}", component_type="platelets",
                          expires_in_days=2)
    seed_wastage_unit(store, "U-FAR", expires_in_days=30)
    seed_wastage_unit(store, "U-STALE", expires_in_days=-1)
    cells = WastageStore(store).expiry_risk(at=NOW, horizon_days=7)
    by_component = {cell.component_type: cell for cell in cells}
    platelets = by_component[ComponentType.PLATELETS]
    assert platelets.daily_demand == Fraction(1)
    assert platelets.expiring_units == 4
    assert platelets.expected_waste == Fraction(2)
    assert platelets.at_risk_units == 2
    assert platelets.band is ExpiryRiskBand.HIGH
    red = by_component[ComponentType.RED_CELLS]
    assert red.already_expired == 1 and red.band is ExpiryRiskBand.HIGH
    assert all("U-FAR" not in cell.unit_ids for cell in cells)
    only_platelets = WastageStore(store).expiry_risk(
        at=NOW, horizon_days=7, component_type=ComponentType.PLATELETS)
    assert [cell.component_type for cell in only_platelets] == [ComponentType.PLATELETS]
    soon = WastageStore(store).expiry_risk(at=NOW + timedelta(days=40),
                                           horizon_days=7)
    assert soon == () or all(cell.expiring_units > 0 for cell in soon)
