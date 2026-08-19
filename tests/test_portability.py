"""Export/import of donor, hospital, and location registries."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from conftest import ACTOR, refused
from veinline.hospital_store import HospitalStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, StorageLocation
from veinline.orders import Hospital
from veinline.portability import EXPORT_SCHEMA, export_data
from veinline.store import Store


def seed_registries(store: Store) -> None:
    HospitalStore(store).create_hospital(Hospital("H-1", "General"), actor=ACTOR)
    LocationStore(store).create_location(
        StorageLocation("FRIDGE-1", "Main fridge", LocationKind.REFRIGERATOR,
                        2.0, 6.0, 500), actor=ACTOR)


def test_export_all_entities_owner_only(store_with_donor: Store, tmp_path: Path) -> None:
    seed_registries(store_with_donor)
    target = tmp_path / "export.jsonl"
    report = export_data(store_with_donor, target, actor=ACTOR)
    assert report.counts == {"donor": 1, "hospital": 1, "location": 1}
    assert report.total == 3
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    lines = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
    assert [line["entity"] for line in lines] == ["donor", "hospital", "location"]
    assert all(line["schema"] == EXPORT_SCHEMA for line in lines)
    assert lines[0]["record"]["donor_id"] == "D-1"
    assert lines[0]["record"]["blood_group"] == "O-"
    trail = store_with_donor.audit_trail("export", target.name)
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
