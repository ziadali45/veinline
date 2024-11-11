import sqlite3
import stat
import threading
from datetime import date
from pathlib import Path

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from veinline.blood import BloodGroup
from veinline.errors import StorageError
from veinline.store import Store


def test_database_created_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "service.db"
    with Store(path):
        pass
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_wal_sidecars_and_existing_database_are_narrowed(tmp_path: Path) -> None:
    path = tmp_path / "service.db"
    with Store(path) as store:
        store.add_donor(make_donor(), actor=ACTOR, today=TODAY)
        for suffix in ("", "-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists():
                assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600, suffix
    path.chmod(0o644)
    with Store(path):
        pass
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_add_get_list_round_trip(store_with_donor: Store) -> None:
    store_with_donor.add_donor(make_donor("D-2", BloodGroup.A_POS), actor=ACTOR, today=TODAY)
    assert store_with_donor.count_donors() == 2
    assert store_with_donor.get_donor("D-1").blood_group is BloodGroup.O_NEG
    only_o = store_with_donor.list_donors(blood_group=BloodGroup.O_NEG)
    assert [donor.donor_id for donor in only_o] == ["D-1"]


def test_duplicate_donor_is_a_conflict(store_with_donor: Store) -> None:
    refused("duplicate_donor",
            lambda: store_with_donor.add_donor(make_donor(), actor=ACTOR, today=TODAY))
    assert store_with_donor.count_donors() == 1


def test_blank_actor_is_refused(store: Store) -> None:
    refused("blank_actor", lambda: store.add_donor(make_donor(), actor="  ", today=TODAY))
    assert store.count_donors() == 0


def test_missing_donor_is_not_found(store: Store) -> None:
    refused("donor_not_found", lambda: store.get_donor("D-404"))


def test_mutation_and_audit_commit_together(store_with_donor: Store) -> None:
    trail = store_with_donor.audit_trail("donor", "D-1")
    assert len(trail) == 1
    assert trail[0]["actor"] == ACTOR
    assert trail[0]["action"] == "donor.add"


def test_failed_transaction_rolls_back_audit(store: Store) -> None:
    with pytest.raises(RuntimeError), store.transaction():
        store.add_donor(make_donor(), actor=ACTOR, today=TODAY)
        raise RuntimeError("simulated failure after write")
    assert store.count_donors() == 0
    assert store.audit_trail("donor", "D-1") == ()


def test_query_helpers_and_deferral_update(store_with_donor: Store) -> None:
    store = store_with_donor
    assert store.exists("SELECT 1 FROM donors WHERE donor_id = ?", ("D-1",))
    assert not store.exists("SELECT 1 FROM donors WHERE donor_id = ?", ("D-9",))
    assert store.scalar("SELECT COUNT(*) FROM donors") == 1
    assert len(store.query("SELECT donor_id FROM donors")) == 1
    updated = store.update_donor_deferral("D-1", deferred_until=date(2027, 3, 1),
                                          reason="low haemoglobin", permanently_deferred=False,
                                          actor=ACTOR)
    assert updated.deferred_until == date(2027, 3, 1)
    assert updated.deferral_reason == "low haemoglobin"
    cleared = store.update_donor_deferral("D-1", deferred_until=None, reason="",
                                          permanently_deferred=False, actor=ACTOR)
    assert cleared.deferred_until is None
    actions = [row["action"] for row in store.audit_trail("donor", "D-1")]
    assert actions == ["donor.add", "donor.deferral", "donor.deferral"]


def test_deferral_without_reason_is_refused(store_with_donor: Store) -> None:
    refused("deferral_without_reason", lambda: store_with_donor.update_donor_deferral(
        "D-1", deferred_until=date(2027, 3, 1), reason="  ", permanently_deferred=False,
        actor=ACTOR))
    assert store_with_donor.get_donor("D-1").deferred_until is None


def test_store_refuses_cross_thread_use(store: Store) -> None:
    failures: list[BaseException] = []

    def misuse() -> None:
        calls = (lambda: store.transaction().__enter__(), lambda: store.query_one("SELECT 1"),
                 lambda: store.scalar("SELECT 1"))
        for call in calls:
            try:
                call()
            except BaseException as exc:
                failures.append(exc)

    thread = threading.Thread(target=misuse)
    thread.start()
    thread.join()
    assert len(failures) == 3
    assert all(getattr(failure, "code", None) == "storage_error" for failure in failures)


def test_unknown_migration_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "service.db"
    with Store(path):
        pass
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO schema_migrations (version, applied_at)"
                     " VALUES (999, '2026-12-24T00:00:00+00:00')")
    with pytest.raises(StorageError) as caught:
        Store(path)
    assert caught.value.code == "storage_error"
    assert "999" in caught.value.message


def test_migration_table_with_wrong_shape_is_storage_error(tmp_path: Path) -> None:
    path = tmp_path / "service.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE schema_migrations (note TEXT)")
    with pytest.raises(StorageError) as caught:
        Store(path)
    assert caught.value.code == "storage_error"
    assert caught.value.message.startswith("migration failed:")


def test_donor_writes_wrap_database_failures(store: Store) -> None:
    # A damaged database (donors table gone) must surface as the typed
    # storage error, never a raw sqlite traceback.
    store.execute("DROP TABLE donors")
    refused("storage_error", lambda: store.add_donor(make_donor(), actor=ACTOR, today=TODAY))
    refused("storage_error", lambda: store.update_donor_deferral(
        "D-1", deferred_until=date(2027, 3, 1), reason="low haemoglobin",
        permanently_deferred=False, actor=ACTOR))
