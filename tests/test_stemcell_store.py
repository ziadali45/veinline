"""Cord registry store: banking, listing, search, reserve/release/discard."""

from __future__ import annotations

import pytest

from conftest import ACTOR, NOW, refused
from stemcell_helpers import RECIPIENT_HLA, make_unbanked, make_unit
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
        units.add_unit(make_unbanked(unit_id), actor=ACTOR)
    assert [unit.unit_id for unit in units.list_units()] == ["CB-1", "CB-2"]


def test_list_units_filters_and_pages(units: StemcellStore) -> None:
    units.add_unit(make_unit("CB-1"), actor=ACTOR)
    units.add_unit(make_unit("CB-2", blood_group=BloodGroup.A_NEG, cryo_tank="TANK-2"),
                   actor=ACTOR)
    units.add_unit(make_unbanked("CB-3", ProcessingStatus.QUARANTINED), actor=ACTOR)
    assert [u.unit_id for u in units.list_units(blood_group=BloodGroup.A_NEG)] == ["CB-2"]
    assert [u.unit_id for u in units.list_units(cryo_tank="TANK-1")] == ["CB-1"]
    assert [u.unit_id for u in units.list_units(
        processing_status=ProcessingStatus.QUARANTINED)] == ["CB-3"]
    assert [u.unit_id for u in units.list_units(
        status=CordUnitStatus.AVAILABLE, limit=2, offset=2)] == ["CB-3"]
    refused("bad_page", lambda: units.list_units(limit=0))


def _seed_search_pool(units: StemcellStore) -> None:
    units.add_unit(make_unit("CB-6"), actor=ACTOR)
    units.add_unit(make_unit("CB-5", hla_a_two="A*11:01"), actor=ACTOR)
    units.add_unit(make_unit("CB-4", hla_a_two="A*11:01", hla_b_two="B*08:01",
                             blood_group=BloodGroup.A_POS), actor=ACTOR)
    units.add_unit(make_unit("CB-LOW", total_nucleated_cells=100_000_000), actor=ACTOR)
    units.add_unit(make_unit("CB-2", hla_a_one="A*11:01", hla_a_two="A*24:02",
                             hla_b_one="B*08:01", hla_b_two="B*18:01"), actor=ACTOR)
    units.add_unit(make_unbanked("CB-Q", ProcessingStatus.QUARANTINED), actor=ACTOR)


def test_search_grades_ranks_and_explains(units: StemcellStore) -> None:
    _seed_search_pool(units)
    outcome = units.search(RECIPIENT_HLA, 20.0)
    assert outcome.considered == 5 and outcome.has_adequate
    assert outcome.adequate_count == 3
    assert [(m.unit.unit_id, m.grade.label, m.adequate) for m in outcome.matches] == [
        ("CB-6", "6/6", True), ("CB-5", "5/6", True), ("CB-4", "4/6", True),
        ("CB-LOW", "6/6", False)]
    assert outcome.matches[-1].refusal_codes == ("tnc_dose_below_minimum",)
    assert [m.unit.unit_id for m in outcome.adequate] == ["CB-6", "CB-5", "CB-4"]
    strict = units.search(RECIPIENT_HLA, 20.0, min_matched=6)
    assert [m.unit.unit_id for m in strict.matches] == ["CB-6", "CB-LOW"]
    grouped = units.search(RECIPIENT_HLA, 20.0, blood_group=BloodGroup.A_POS)
    assert grouped.considered == 1 and grouped.matches[0].unit.unit_id == "CB-4"
    paged = units.search(RECIPIENT_HLA, 20.0, limit=1, offset=3)
    assert [m.unit.unit_id for m in paged.matches] == ["CB-LOW"] and paged.has_adequate


def test_search_no_adequate_and_bad_inputs(units: StemcellStore) -> None:
    units.add_unit(make_unit("CB-LOW", total_nucleated_cells=100_000_000), actor=ACTOR)
    outcome = units.search(RECIPIENT_HLA, 20.0)
    assert not outcome.has_adequate and outcome.adequate_count == 0
    assert outcome.matches[0].grade.label == "6/6"
    refused("invalid_min_match", lambda: units.search(RECIPIENT_HLA, 20.0, min_matched=3))
    refused("implausible_recipient_weight", lambda: units.search(RECIPIENT_HLA, 500.0))
    refused("bad_page", lambda: units.search(RECIPIENT_HLA, 20.0, offset=-1))


def test_reserve_release_cycle(units: StemcellStore, store: Store) -> None:
    _seed_search_pool(units)
    held = units.reserve("CB-5", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW)
    assert held.grade.label == "5/6" and held.unit.status is CordUnitStatus.RESERVED
    assert held.unit.reserved_for == "R-1" and held.unit.reserved_at == NOW
    assert "CB-5" not in [m.unit.unit_id for m in units.search(RECIPIENT_HLA, 20.0).matches]
    refused("cord_unit_reserved", lambda: units.reserve(
        "CB-5", "R-2", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    refused("cord_unit_reserved", lambda: units.discard(
        "CB-5", DiscardReason.CONTAMINATION, actor=ACTOR, at=NOW))
    released = units.release("CB-5", actor=ACTOR, at=NOW, reason="recipient transplanted")
    assert released.status is CordUnitStatus.AVAILABLE and released.reserved_for is None
    assert released.searchable
    refused("cord_unit_not_reserved", lambda: units.release("CB-5", actor=ACTOR, at=NOW))
    actions = [row["action"] for row in store.audit_trail("stemcell", "CB-5")]
    assert actions == ["stemcell.unit_added", "stemcell.unit_reserved",
                       "stemcell.unit_released"]


def test_reserve_refuses_inadequate_and_unsearchable(units: StemcellStore) -> None:
    _seed_search_pool(units)
    refused("unit_not_adequate", lambda: units.reserve(
        "CB-LOW", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    refused("unit_not_adequate", lambda: units.reserve(
        "CB-4", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW, min_matched=5))
    refused("cord_unit_not_cryopreserved", lambda: units.reserve(
        "CB-Q", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    refused("blank_recipient_ref", lambda: units.reserve(
        "CB-6", " ", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    refused("cord_unit_not_found", lambda: units.reserve(
        "CB-404", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))


def test_discard_reasons_and_terminal_state(units: StemcellStore, store: Store) -> None:
    units.add_unit(make_unit("CB-1", notes="banked"), actor=ACTOR)
    refused("discard_detail_required", lambda: units.discard(
        "CB-1", DiscardReason.OTHER, actor=ACTOR, at=NOW))
    discarded = units.discard("CB-1", DiscardReason.OTHER, actor=ACTOR, at=NOW,
                              notes="bag seal failed inspection")
    assert discarded.status is CordUnitStatus.DISCARDED
    assert discarded.discard_reason is DiscardReason.OTHER
    assert discarded.notes == "banked; bag seal failed inspection"
    assert not discarded.searchable
    refused("cord_unit_discarded", lambda: units.discard(
        "CB-1", DiscardReason.CLOTTED, actor=ACTOR, at=NOW))
    refused("cord_unit_discarded", lambda: units.reserve(
        "CB-1", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    trail = store.audit_trail("stemcell", "CB-1")
    assert trail[-1]["action"] == "stemcell.unit_discarded"
    assert "other" in trail[-1]["detail"]


def test_reserve_race_guard_rolls_back(units: StemcellStore, store: Store,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    units.add_unit(make_unit("CB-1"), actor=ACTOR)
    monkeypatch.setattr(units, "_update_guarded", lambda *args: 0)
    refused("cord_unit_reserved", lambda: units.reserve(
        "CB-1", "R-1", RECIPIENT_HLA, 20.0, actor=ACTOR, at=NOW))
    assert units.get_unit("CB-1").status is CordUnitStatus.AVAILABLE
    actions = [row["action"] for row in store.audit_trail("stemcell", "CB-1")]
    assert actions == ["stemcell.unit_added"]
