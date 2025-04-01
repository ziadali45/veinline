"""Cord registry store: banking, listing, search, reserve/release/discard."""

from __future__ import annotations

import pytest

from conftest import ACTOR, NOW, refused
from stemcell_helpers import make_unit
from veinline.blood import BloodGroup
from veinline.stemcell import CordUnitStatus, DiscardReason, ProcessingStatus
from veinline.stemcell_store import StemcellStore
from veinline.store import Store


@pytest.fixture()
def units(store: Store) -> StemcellStore:
    return StemcellStore(store)


def test_add_get_and_audit(units: StemcellStore, store: Store) -> None:
    added = units.add_unit(make_unit(), actor=ACTOR)
    assert added == units.get_unit(" CB-1 ")
    assert added.hla.a == ("A*02:01", "A*03:01") and added.searchable
    trail = store.audit_trail("stemcell", "CB-1")
    assert [row["action"] for row in trail] == ["stemcell.unit_added"]
    assert trail[0]["actor"] == ACTOR and "TANK-1/POS-CB-1" in trail[0]["detail"]
    assert "TNC 1200000000" in trail[0]["detail"]


def test_add_refuses_duplicates_positions_and_entry_states(units: StemcellStore) -> None:
    units.add_unit(make_unit(), actor=ACTOR)
    refused("duplicate_cord_unit", lambda: units.add_unit(make_unit(), actor=ACTOR))
    refused("cryo_position_occupied", lambda: units.add_unit(
        make_unit("CB-2", cryo_position="POS-CB-1"), actor=ACTOR))
    # Same position in another tank is a different physical slot.
    units.add_unit(make_unit("CB-2", cryo_tank="TANK-2", cryo_position="POS-CB-1"),
                   actor=ACTOR)
    refused("unit_entry_status", lambda: units.add_unit(make_unit(
        "CB-3", status=CordUnitStatus.RESERVED, reserved_for="R-1", reserved_at=NOW),
        actor=ACTOR))
    refused("unit_entry_status", lambda: units.add_unit(make_unit(
        "CB-3", status=CordUnitStatus.DISCARDED, discard_reason=DiscardReason.CLOTTED),
        actor=ACTOR))
    refused("cord_unit_not_found", lambda: units.get_unit("CB-404"))
    refused("blank_actor", lambda: units.add_unit(make_unit("CB-3"), actor=" "))


def test_unbanked_units_share_no_position(units: StemcellStore) -> None:
    for unit_id in ("CB-1", "CB-2"):
        units.add_unit(make_unit(unit_id, processing_status=ProcessingStatus.COLLECTED,
                                 cryo_tank=None, cryo_position=None), actor=ACTOR)
    assert [unit.unit_id for unit in units.list_units()] == ["CB-1", "CB-2"]


def test_list_units_filters_and_pages(units: StemcellStore) -> None:
    units.add_unit(make_unit("CB-1"), actor=ACTOR)
    units.add_unit(make_unit("CB-2", blood_group=BloodGroup.A_NEG, cryo_tank="TANK-2"),
                   actor=ACTOR)
    units.add_unit(make_unit("CB-3", processing_status=ProcessingStatus.QUARANTINED,
                             cryo_tank=None, cryo_position=None), actor=ACTOR)
    assert [u.unit_id for u in units.list_units(blood_group=BloodGroup.A_NEG)] == ["CB-2"]
    assert [u.unit_id for u in units.list_units(cryo_tank="TANK-1")] == ["CB-1"]
    assert [u.unit_id for u in units.list_units(
        processing_status=ProcessingStatus.QUARANTINED)] == ["CB-3"]
    assert [u.unit_id for u in units.list_units(
        status=CordUnitStatus.AVAILABLE, limit=2, offset=2)] == ["CB-3"]
    refused("bad_page", lambda: units.list_units(limit=0))
