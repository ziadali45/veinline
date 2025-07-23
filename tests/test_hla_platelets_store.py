"""HLA platelet store: snapshots, history, summary, ranking, audit."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

import pytest

from conftest import ACTOR, NOW, make_donor, refused
from veinline.hla_platelets import (
    AntibodyPanel,
    CciEpisode,
    CciTiming,
    CrossmatchResult,
    DonorHlaTyping,
    PatientHlaTyping,
    PlateletMatchGrade,
    RefractorinessStatus,
)
from veinline.hla_platelets_store import HlaPlateletStore
from veinline.store import Store


@pytest.fixture()
def hla(store: Store) -> HlaPlateletStore:
    return HlaPlateletStore(store)


PATIENT_A = ("A*02:01", "A*03:01")
PATIENT_B = ("B*07:02", "B*44:02")


_BASE_PATIENT = PatientHlaTyping(
    patient_ref="P-1", hla_a_one=PATIENT_A[0], hla_a_two=PATIENT_A[1],
    hla_b_one=PATIENT_B[0], hla_b_two=PATIENT_B[1], typed_at=NOW)


def patient_typing(**changes: object) -> PatientHlaTyping:
    return replace(_BASE_PATIENT, **changes)  # type: ignore[arg-type]


def donor_typing(donor_id: str, a: tuple[str, str] = PATIENT_A,
                 b: tuple[str, str] = PATIENT_B) -> DonorHlaTyping:
    return DonorHlaTyping(a[0], a[1], b[0], b[1], NOW, donor_id=donor_id)


def seed_donors(store: Store, *donor_ids: str) -> None:
    for donor_id in donor_ids:
        store.add_donor(make_donor(donor_id), actor=ACTOR, today=NOW.date())


def test_typing_snapshots_replace_whole_and_audit(store: Store, hla: HlaPlateletStore) -> None:
    hla.record_patient_typing(patient_typing(), actor=ACTOR)
    retyped = hla.record_patient_typing(
        patient_typing(hla_a_two="A*11:01", typed_at=NOW + timedelta(days=1)), actor=ACTOR)
    stored = hla.patient_typing("P-1")
    assert stored == retyped
    assert stored is not None and stored.typing.antigens == ("A2", "A11", "B7", "B44")
    assert hla.patient_typing("P-UNKNOWN") is None
    seed_donors(store, "D-1")
    hla.record_donor_typing(donor_typing("D-1"), actor=ACTOR)
    hla.record_donor_typing(donor_typing("D-1", a=("A*01:01", "A*02:01")), actor=ACTOR)
    assert [record.donor_id for record in hla.list_donor_typings()] == ["D-1"]
    stored_donor = hla.donor_typing("D-1")
    assert stored_donor is not None and stored_donor.typing.antigens[0] == "A1"
    assert hla.donor_typing("D-UNKNOWN") is None
    rows = store.query("SELECT action, entity_type, actor FROM audit_log"
                       " WHERE action LIKE 'hla%' ORDER BY audit_id")
    assert [(row["action"], row["entity_type"], row["actor"]) for row in rows] == [
        ("hla_patient_typing.record", "hla_patient_typing", ACTOR),
        ("hla_patient_typing.record", "hla_patient_typing", ACTOR),
        ("hla_donor_typing.record", "hla_donor_typing", ACTOR),
        ("hla_donor_typing.record", "hla_donor_typing", ACTOR),
    ]


def test_donor_typing_needs_a_registered_donor_and_an_actor(hla: HlaPlateletStore) -> None:
    refused("donor_not_found", lambda: hla.record_donor_typing(donor_typing("D-9"), actor=ACTOR))
    refused("blank_actor", lambda: hla.record_patient_typing(patient_typing(), actor=" "))


def test_antibody_history_latest_panel_decides(hla: HlaPlateletStore) -> None:
    hla.record_patient_typing(patient_typing(), actor=ACTOR)
    first = AntibodyPanel("AB-1", "P-1", ("A11",), 10, 100, NOW)
    second = AntibodyPanel("AB-2", "P-1", ("A11", "B35"), 85, 100, NOW + timedelta(days=30))
    hla.record_antibody_panel(first, actor=ACTOR)
    hla.record_antibody_panel(second, actor=ACTOR)
    assert hla.latest_antibody_panel("P-1") == second
    assert len(hla.antibody_history("P-1")) == 2
    summary = hla.patient_summary("P-1")
    assert summary.antibody_panels == 2
    assert summary.specificities == ("A11", "B35")
    assert summary.latest_panel is not None
    assert summary.latest_panel.pra_percent == Fraction(85)
    refused("duplicate_antibody_panel", lambda: hla.record_antibody_panel(second, actor=ACTOR))


def test_self_antibody_refused_from_either_direction(hla: HlaPlateletStore) -> None:
    # Panel first: a later typing that makes it a self-antibody is refused.
    hla.record_antibody_panel(AntibodyPanel("AB-1", "P-1", ("A2",), 10, 100, NOW), actor=ACTOR)
    refused("antibody_against_self",
            lambda: hla.record_patient_typing(patient_typing(), actor=ACTOR))
    # Typing first: the panel naming an own antigen is refused.
    hla.record_patient_typing(patient_typing(patient_ref="P-2"), actor=ACTOR)
    refused("antibody_against_self", lambda: hla.record_antibody_panel(
        AntibodyPanel("AB-2", "P-2", ("B44",), 10, 100, NOW), actor=ACTOR))


def poor_episode(episode_id: str, days: int) -> CciEpisode:
    return CciEpisode(episode_id, "P-1", NOW + timedelta(days=days), CciTiming.ONE_HOUR,
                      Fraction(10), Fraction(15), Fraction(9, 5), Fraction(3))


def test_cci_episodes_drive_the_patient_summary(store: Store, hla: HlaPlateletStore) -> None:
    hla.record_cci_episode(poor_episode("CCI-1", 0), actor=ACTOR)
    summary = hla.patient_summary("P-1")
    assert summary.typing is None
    assert summary.assessment.status is RefractorinessStatus.POOR_RESPONSE
    hla.record_cci_episode(poor_episode("CCI-2", 1), actor=ACTOR)
    summary = hla.patient_summary("P-1")
    assert summary.assessment.refractory
    assert summary.assessment.latest_cci == Fraction(3000)
    assert [episode.episode_id for episode in hla.cci_episodes("P-1")] == ["CCI-1", "CCI-2"]
    refused("duplicate_cci_episode",
            lambda: hla.record_cci_episode(poor_episode("CCI-2", 2), actor=ACTOR))
    audit = store.audit_trail("hla_cci_episode", "CCI-2")
    assert audit and "CCI 3000 poor" in audit[0]["detail"]


def test_ranked_donors_exclude_targeted_and_report_untyped(
        store: Store, hla: HlaPlateletStore) -> None:
    untyped = hla.ranked_donors("P-1")
    assert untyped.selection is None
    assert untyped.reason_codes == ("patient_not_typed",)
    hla.record_patient_typing(patient_typing(), actor=ACTOR)
    hla.record_antibody_panel(
        AntibodyPanel("AB-1", "P-1", ("A11",), 40, 100, NOW), actor=ACTOR)
    seed_donors(store, "D-EXACT", "D-TARGETED", "D-BX")
    hla.record_donor_typing(donor_typing("D-EXACT"), actor=ACTOR)
    hla.record_donor_typing(donor_typing("D-TARGETED", a=("A*02:01", "A*11:01")), actor=ACTOR)
    hla.record_donor_typing(donor_typing("D-BX", a=("A*02:01", "A*26:01")), actor=ACTOR)
    ranked = hla.ranked_donors("P-1", crossmatch={"D-BX": CrossmatchResult.COMPATIBLE})
    assert ranked.reason_codes == ()
    assert ranked.selection is not None
    assert [(match.donor_id, match.grade) for match in ranked.selection.ranked] == [
        ("D-EXACT", PlateletMatchGrade.A), ("D-BX", PlateletMatchGrade.BX)]
    assert [match.donor_id for match in ranked.selection.excluded] == ["D-TARGETED"]
    # Crossmatch-incompatible everywhere leaves no selectable donor.
    none_left = hla.ranked_donors("P-1", crossmatch={
        "D-EXACT": CrossmatchResult.INCOMPATIBLE, "D-BX": CrossmatchResult.INCOMPATIBLE})
    assert none_left.reason_codes == ("no_selectable_donor",)
    assert none_left.selection is not None and not none_left.selection.has_match
