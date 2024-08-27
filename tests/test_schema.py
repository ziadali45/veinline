import sqlite3

import pytest

from conftest import ACTOR, TODAY, make_donor
from veinline.store import Store


def table_names(store: Store) -> set[str]:
    rows = store.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def test_donation_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 2
    assert {
        "collection_sessions",
        "donor_assessments",
        "donor_deferrals",
        "donations",
        "donor_reactions",
    } <= table_names(store)


def test_donation_foreign_keys_are_enforced(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.transaction():
        store.execute(
            "INSERT INTO donations (donation_id, donor_id, donation_type, blood_group,"
            " collected_at, volume_ml) VALUES (?, ?, ?, ?, ?, ?)",
            ("DON-1", "D-404", "whole_blood", "O-", "2026-12-24T09:30:00+00:00", 450),
        )


def test_donation_volume_check_constraint(store_with_donor: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store_with_donor.transaction():
        store_with_donor.execute(
            "INSERT INTO donations (donation_id, donor_id, donation_type, blood_group,"
            " collected_at, volume_ml) VALUES (?, ?, ?, ?, ?, ?)",
            ("DON-1", "D-1", "whole_blood", "O-", "2026-12-24T09:30:00+00:00", 0),
        )
    assert store_with_donor.scalar("SELECT COUNT(*) FROM donations") == 0


def test_reopening_database_keeps_schema_and_data(store_with_donor: Store) -> None:
    path = store_with_donor.path
    version = store_with_donor.schema_version
    store_with_donor.close()
    with Store(path) as reopened:
        assert reopened.schema_version == version
        assert reopened.get_donor("D-1").full_name == "Ada Example"
        reopened.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
        assert reopened.count_donors() == 2


def test_component_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 3
    assert {"component_units", "component_parents"} <= table_names(store)
    columns = {str(row[1]) for row in store.query("PRAGMA table_info(component_units)")}
    assert {"unit_id", "donation_id", "parent_unit_id", "expires_at", "location_id"} <= columns


def test_testing_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 4
    assert {"test_results", "lookback_cases", "donor_antibodies"} <= table_names(store)


def test_inventory_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 5
    assert {
        "storage_locations",
        "component_movements",
        "temperature_readings",
        "stock_targets",
    } <= table_names(store)


def test_order_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 6
    assert {"hospitals", "hospital_orders", "order_lines"} <= table_names(store)
    columns = {str(row[1]) for row in store.query("PRAGMA table_info(order_lines)")}
    assert {"patient_ref", "required_antigens", "antibody_screen_negative"} <= columns


def test_allocation_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 7
    assert {"allocations", "unit_antigen_results", "crossmatches"} <= table_names(store)


def test_dispatch_schema_tables_exist(store: Store) -> None:
    assert store.schema_version >= 8
    assert {
        "issues",
        "issue_units",
        "shipments",
        "shipment_units",
        "custody_events",
        "shipment_temperatures",
        "unit_returns",
    } <= table_names(store)
