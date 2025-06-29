"""Export/import of donor, hospital, and location registries."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from conftest import ACTOR, TODAY, refused
from veinline.hospital_store import HospitalStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.orders import Hospital, HospitalStatus
from veinline.portability import EXPORT_SCHEMA, export_data, import_data
from veinline.store import Store


@pytest.fixture()
def registries(store_with_donor: Store) -> Store:
    HospitalStore(store_with_donor).create_hospital(Hospital("H-1", "General"), actor=ACTOR)
    LocationStore(store_with_donor).create_location(
        StorageLocation("FRIDGE-1", "Main fridge", LocationKind.REFRIGERATOR,
                        2.0, 6.0, 500), actor=ACTOR)
    return store_with_donor


def test_export_all_entities_owner_only(registries: Store, tmp_path: Path) -> None:
    target = tmp_path / "export.jsonl"
    report = export_data(registries, target, actor=ACTOR)
    assert report.counts == {"donor": 1, "hospital": 1, "location": 1}
    assert report.total == 3
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    lines = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
    assert [line["entity"] for line in lines] == ["donor", "hospital", "location"]
    assert all(line["schema"] == EXPORT_SCHEMA for line in lines)
    assert lines[0]["record"]["donor_id"] == "D-1"
    assert lines[0]["record"]["blood_group"] == "O-"
    trail = registries.audit_trail("export", target.name)
    assert trail and trail[0]["action"] == "data.export"


def test_export_selected_entities_and_refusals(store_with_donor: Store, tmp_path: Path) -> None:
    target = tmp_path / "donors.jsonl"
    report = export_data(store_with_donor, target, actor=ACTOR, entities=["donor"])
    assert report.counts == {"donor": 1}
    refused("export_exists",
            lambda: export_data(store_with_donor, target, actor=ACTOR, entities=["donor"]))
    assert export_data(store_with_donor, target, actor=ACTOR,
                       entities=["donor"], force=True).total == 1
    refused("unknown_entity",
            lambda: export_data(store_with_donor, tmp_path / "x.jsonl", actor=ACTOR,
                                entities=["unit"]))
    refused("duplicate_entity",
            lambda: export_data(store_with_donor, tmp_path / "x.jsonl", actor=ACTOR,
                                entities=["donor", "donor"]))
    refused("no_entities_selected",
            lambda: export_data(store_with_donor, tmp_path / "x.jsonl", actor=ACTOR, entities=[]))
    refused("blank_actor",
            lambda: export_data(store_with_donor, tmp_path / "x.jsonl", actor=""))


def write_import(path: Path, entries: list[object]) -> Path:
    lines = [entry if isinstance(entry, str) else json.dumps(entry) for entry in entries]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def donor_entry(donor_id: str = "D-9", **overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "donor_id": donor_id, "full_name": "Imported Donor", "blood_group": "A+",
        "date_of_birth": "1985-01-15", "sex": "male", "weight_kg": 80.0, "contact": "",
        "deferred_until": None, "deferral_reason": "", "permanently_deferred": False}
    record.update(overrides)
    return {"schema": EXPORT_SCHEMA, "entity": "donor", "record": record}


def test_export_import_round_trip_preserves_statuses(
        registries: Store, tmp_path: Path) -> None:
    HospitalStore(registries).transition_hospital(
        "H-1", HospitalStatus.SUSPENDED, actor=ACTOR)
    exported = tmp_path / "export.jsonl"
    export_data(registries, exported, actor=ACTOR)
    with Store(tmp_path / "fresh.db") as fresh:
        report = import_data(fresh, exported, actor=ACTOR, today=TODAY)
        assert report.counts == {"donor": 1, "hospital": 1, "location": 1}
        assert report.total == 3 and not report.dry_run
        assert fresh.get_donor("D-1") == registries.get_donor("D-1")
        hospital = HospitalStore(fresh).get_hospital("H-1")
        assert hospital.status is HospitalStatus.SUSPENDED
        location = LocationStore(fresh).get_location("FRIDGE-1")
        assert location.capacity_units == 500
        assert fresh.audit_trail("import", exported.name)


def test_import_dry_run_writes_nothing(store: Store, tmp_path: Path) -> None:
    source = write_import(tmp_path / "in.jsonl", [donor_entry(), donor_entry("D-10")])
    report = import_data(store, source, actor=ACTOR, dry_run=True, today=TODAY)
    assert report.dry_run and report.counts["donor"] == 2 and report.total == 2
    assert store.count_donors() == 0  # nothing imported
    refused("blank_actor", lambda: import_data(store, source, actor="", today=TODAY))


def test_import_duplicate_in_file_and_database_refused(
        store_with_donor: Store, tmp_path: Path) -> None:
    duplicated = write_import(tmp_path / "dup.jsonl", [donor_entry(), donor_entry()])
    refused("import_duplicate",
            lambda: import_data(store_with_donor, duplicated, actor=ACTOR, today=TODAY))
    existing = write_import(tmp_path / "existing.jsonl", [donor_entry("D-1")])
    refused("import_duplicate",
            lambda: import_data(store_with_donor, existing, actor=ACTOR, today=TODAY))
    assert store_with_donor.count_donors() == 1


def test_import_is_all_or_nothing(store: Store, tmp_path: Path) -> None:
    bad_hospital = {"schema": EXPORT_SCHEMA, "entity": "hospital", "record": {
        "hospital_id": "H-1", "name": "General", "status": "demolished",
        "contact": "", "notes": ""}}
    source = write_import(tmp_path / "mixed.jsonl", [donor_entry(), bad_hospital])
    refused("import_invalid", lambda: import_data(store, source, actor=ACTOR, today=TODAY))
    assert store.count_donors() == 0


def test_import_strict_validation(store: Store, tmp_path: Path) -> None:
    cases: list[list[object]] = [
        ["not json"],
        [{"schema": "other/9", "entity": "donor", "record": {}}],
        [{"schema": EXPORT_SCHEMA, "entity": "unit", "record": {}}],
        [donor_entry(weight_kg="heavy")],
        [donor_entry(permanently_deferred="yes")],
        [donor_entry(date_of_birth="15/01/1985")],
        [donor_entry(blood_group="X-")],
        [donor_entry(nickname="extra")],
        [donor_entry(date_of_birth="2999-01-01")],
    ]
    for index, entries in enumerate(cases):
        source = write_import(tmp_path / f"bad-{index}.jsonl", entries)
        refused("import_invalid",
                lambda source=source: import_data(store, source, actor=ACTOR, today=TODAY))
    empty = write_import(tmp_path / "empty.jsonl", [])
    refused("import_invalid", lambda: import_data(store, empty, actor=ACTOR, today=TODAY))
    refused("import_not_found",
            lambda: import_data(store, tmp_path / "absent.jsonl", actor=ACTOR, today=TODAY))
    assert store.count_donors() == 0


def test_export_refuses_live_database_and_unwritable_target(
        store_with_donor: Store, tmp_path: Path) -> None:
    refused("export_target_is_source",
            lambda: export_data(store_with_donor, store_with_donor.path, actor=ACTOR,
                                entities=["donor"], force=True))
    directory_target = tmp_path / "a-directory"
    directory_target.mkdir()
    refused("export_failed",
            lambda: export_data(store_with_donor, directory_target, actor=ACTOR,
                                entities=["donor"], force=True))
    assert list(directory_target.iterdir()) == []
    assert store_with_donor.count_donors() == 1  # source untouched


def test_import_refuses_non_utf8_empty_and_misshapen_entries(
        store: Store, tmp_path: Path) -> None:
    binary = tmp_path / "binary.jsonl"
    binary.write_bytes(b"\xff\xfe not utf-8 \x80\n")
    refused("import_invalid", lambda: import_data(store, binary, actor=ACTOR, today=TODAY))
    blank = tmp_path / "blank.jsonl"
    blank.write_text("", encoding="utf-8")
    refused("import_invalid", lambda: import_data(store, blank, actor=ACTOR, today=TODAY))
    extra_key = donor_entry()
    extra_key["comment"] = "surprise"
    misshapen = write_import(tmp_path / "misshapen.jsonl", [extra_key])
    refused("import_invalid",
            lambda: import_data(store, misshapen, actor=ACTOR, today=TODAY))
    assert store.count_donors() == 0
