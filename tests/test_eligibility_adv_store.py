"""Advanced eligibility store: recorded assessments and summary."""

from veinline.store import Store


def test_migration_v54_tables(store: Store) -> None:
    assert store.schema_version == 54
    tables = {str(row[0]) for row in store.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"eligibility_adv_assessments", "eligibility_adv_findings"} <= tables
