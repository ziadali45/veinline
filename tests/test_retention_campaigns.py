"""Retention mutations: distance profiles, snapshots, campaigns."""

from datetime import date

from conftest import ACTOR, refused
from retention_helpers import AS_OF, at, seed_retention_base
from veinline import retention as rt
from veinline.retention_store import RetentionStore
from veinline.store import Store


def audit_actions(store: Store, entity_type: str, entity_id: str) -> list[str]:
    return [row["action"] for row in store.audit_trail(entity_type, entity_id)]


def test_record_distance_upsert_and_audit(store: Store) -> None:
    seed_retention_base(store)
    retention = RetentionStore(store)
    assert retention.get_profile("D-1") is None
    profile = retention.record_distance(
        "D-1", rt.DistanceBand.FAR, actor=ACTOR, at=at(AS_OF), notes="rural")
    assert profile.distance_band is rt.DistanceBand.FAR
    assert profile.actor == ACTOR and profile.notes == "rural"
    moved = retention.record_distance(
        "D-1", rt.DistanceBand.NEAR, actor=ACTOR, at=at(AS_OF))
    assert moved.distance_band is rt.DistanceBand.NEAR
    assert audit_actions(store, "retention_profile", "D-1") == [
        "retention.distance_recorded", "retention.distance_recorded"]
    history = retention.histories(as_of=AS_OF)[0]
    assert history.distance_band is rt.DistanceBand.NEAR
    refused("unknown_distance_band", lambda: retention.record_distance(
        "D-1", rt.DistanceBand.UNKNOWN, actor=ACTOR))
    refused("donor_not_found", lambda: retention.record_distance(
        "D-404", rt.DistanceBand.FAR, actor=ACTOR))
    refused("blank_actor", lambda: retention.record_distance(
        "D-1", rt.DistanceBand.FAR, actor=" "))


def test_snapshot_donor_freezes_judgement(store: Store) -> None:
    seed_retention_base(store)
    retention = RetentionStore(store)
    snapshot = retention.snapshot_donor(
        "D-1", as_of=AS_OF, actor=ACTOR, at=at(AS_OF))
    assert snapshot.snapshot_id == "RET-SNAP-D-1-1"
    assert snapshot.lifecycle_state is rt.LifecycleState.LAPSED
    assert snapshot.risk_score == 54
    assert (snapshot.recency_points, snapshot.frequency_points,
            snapshot.deferral_points, snapshot.distance_points) == (30, 14, 3, 7)
    assert (snapshot.donation_count, snapshot.component_count) == (2, 3)
    assert snapshot.first_donation_on == date(2024, 6, 1)
    assert snapshot.last_donation_on == date(2025, 6, 1)
    second = retention.snapshot_donor(
        "D-1", as_of=AS_OF, actor=ACTOR, at=at(AS_OF), snapshot_id="SNAP-X")
    assert second.snapshot_id == "SNAP-X"
    listed = retention.list_snapshots(donor_id="D-1")
    assert [item.snapshot_id for item in listed] == ["RET-SNAP-D-1-1", "SNAP-X"]
    assert audit_actions(store, "retention_snapshot", "RET-SNAP-D-1-1") == [
        "retention.snapshot_recorded"]
    refused("duplicate_retention_snapshot", lambda: retention.snapshot_donor(
        "D-2", as_of=AS_OF, actor=ACTOR, snapshot_id="SNAP-X"))
    refused("donor_not_found", lambda: retention.snapshot_donor(
        "D-404", as_of=AS_OF, actor=ACTOR))
    refused("blank_actor", lambda: retention.snapshot_donor(
        "D-1", as_of=AS_OF, actor=""))


def test_create_campaign_targets_only_lapsed_eligible(store: Store) -> None:
    seed_retention_base(store)
    retention = RetentionStore(store)
    result = retention.create_campaign(
        "RC-1", "Winter return", as_of=AS_OF, actor=ACTOR, at=at(AS_OF),
        distances={"D-1": rt.DistanceBand.FAR})
    # D-4 is lapsed but opted out; D-5 never donated; D-2/D-3 active.
    assert [target.donor_id for target in result.targets] == ["D-1"]
    target = result.targets[0]
    assert target.target_rank == 1 and target.risk_score == 59
    assert target.reason_codes == ("lapsed_over_a_year", "deferral_history",
                                   "far_distance")
    assert result.campaign.target_count == 1
    assert result.snapshots[0].snapshot_id == target.snapshot_id
    assert result.snapshots[0].distance_band is rt.DistanceBand.FAR
    assert retention.get_campaign("RC-1").name == "Winter return"
    assert retention.list_targets("RC-1") == result.targets
    assert [item.campaign_id for item in retention.list_campaigns()] == ["RC-1"]
    assert audit_actions(store, "reactivation_campaign", "RC-1") == [
        "retention.campaign_created"]
    profile = retention.get_profile("D-1")
    assert profile is not None and profile.distance_band is rt.DistanceBand.FAR


def test_create_campaign_refusals_roll_back(store: Store) -> None:
    seed_retention_base(store)
    retention = RetentionStore(store)
    retention.create_campaign("RC-1", "Winter return", as_of=AS_OF,
                              actor=ACTOR, at=at(AS_OF))
    refused("duplicate_reactivation_campaign", lambda: retention.create_campaign(
        "RC-1", "Again", as_of=AS_OF, actor=ACTOR))
    refused("no_reactivation_targets", lambda: retention.create_campaign(
        "RC-2", "Too strict", as_of=AS_OF, actor=ACTOR, min_score=99,
        distances={"D-2": rt.DistanceBand.FAR}))
    # The refused run recorded neither campaign nor distance band.
    assert [item.campaign_id for item in retention.list_campaigns()] == ["RC-1"]
    assert retention.get_profile("D-2") is None
    refused("donor_not_found", lambda: retention.create_campaign(
        "RC-3", "Ghost", as_of=AS_OF, actor=ACTOR,
        distances={"D-404": rt.DistanceBand.NEAR}))
    refused("blank_actor", lambda: retention.create_campaign(
        "RC-4", "Anon", as_of=AS_OF, actor=" "))
    refused("limit_out_of_range", lambda: retention.create_campaign(
        "RC-5", "Huge", as_of=AS_OF, actor=ACTOR, limit=1001))
    refused("reactivation_campaign_not_found",
            lambda: retention.get_campaign("RC-404"))
