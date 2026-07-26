"""Administration persistence: audited flow, blocks, standing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, audit_values, refused
from veinline import administration as adm
from veinline import administration_monitoring as mon
from veinline.administration_store import AdministrationStore
from veinline.blood import ComponentType
from veinline.store import Store

T0 = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def episode(episode_id: str = "EP-1", **changes: object) -> adm.Episode:
    values: dict[str, object] = {
        "episode_id": episode_id, "patient_ref": "PAT-9", "unit_id": "U-100",
        "component_type": ComponentType.RED_CELLS, "indication": "anaemia",
        "prescribed_volume_ml": 280, "prescribed_rate_ml_hr": 400,
        "consent_confirmed": True, "planned_at": T0}
    values.update(changes)
    return adm.Episode(**values)  # type: ignore[arg-type]


def check(check_id: str = "CHK-1", minutes: int = 10, **changes: object) -> adm.BedsideCheck:
    values: dict[str, object] = {
        "check_id": check_id, "episode_id": "EP-1", "checker_one": "nurse-1",
        "checker_two": "nurse-2", "unit_match": True, "patient_match": True,
        "checked_at": at(minutes)}
    values.update(changes)
    return adm.BedsideCheck(**values)  # type: ignore[arg-type]


def vitals(observation_id: str, phase: mon.VitalsPhase, minutes: int,
           **changes: object) -> mon.VitalsObservation:
    values: dict[str, object] = {
        "observation_id": observation_id, "episode_id": "EP-1", "phase": phase,
        "observed_at": at(minutes), "temperature_tenths_c": 365, "pulse_bpm": 72,
        "systolic_mmhg": 120, "diastolic_mmhg": 80}
    values.update(changes)
    return mon.VitalsObservation(**values)  # type: ignore[arg-type]


def planned(store: Store) -> AdministrationStore:
    area = AdministrationStore(store)
    area.plan(episode(), at=T0, actor=ACTOR)
    return area


def running(store: Store) -> AdministrationStore:
    area = planned(store)
    area.record_vitals(vitals("OBS-1", mon.VitalsPhase.BASELINE, 5), at=at(5), actor=ACTOR)
    area.record_check(check(), at=at(10), actor=ACTOR)
    area.start("EP-1", "EV-1", at=at(15), actor=ACTOR)
    return area


def test_full_flow_audited_and_standing_exact(store: Store) -> None:
    area = running(store)
    area.record_vitals(vitals("OBS-2", mon.VitalsPhase.FIFTEEN_MINUTE, 30,
                              temperature_tenths_c=366), at=at(30), actor=ACTOR)
    area.interrupt("EP-1", "EV-2", at=at(45), infused_ml=140, reason="cannula check",
                   actor=ACTOR)
    area.resume("EP-1", "EV-3", at=at(60), actor=ACTOR)
    done = area.complete("EP-1", "EV-4", at=at(74), infused_ml=280, actor=ACTOR)
    assert done.status is adm.EpisodeStatus.COMPLETED and done.ended_at == at(74)
    area.record_vitals(vitals("OBS-3", mon.VitalsPhase.COMPLETION, 80), at=at(80),
                       actor=ACTOR)
    standing = area.standing("EP-1", at=at(80))
    assert standing.ok and standing.check is not None and standing.check.passed
    # 15->45 and 60->74 infusing; wall 15->74, so no hourly set due.
    assert (standing.duration.infusion_minutes, standing.duration.wall_minutes) == (44, 59)
    assert standing.volume.residual_ml == 0 and standing.volume.wastage_ml == 0
    assert audit_values(store, "action") == [
        "administration.planned", "administration.vitals", "administration.checked",
        "administration.started", "administration.vitals", "administration.interrupted",
        "administration.resumed", "administration.completed", "administration.vitals"]
    assert [item.kind for item in area.events("EP-1")] == [
        adm.EventKind.STARTED, adm.EventKind.INTERRUPTED, adm.EventKind.RESUMED,
        adm.EventKind.COMPLETED]
    assert len(area.checks("EP-1")) == 1 and len(area.vitals("EP-1")) == 3


def test_mismatch_blocks_start_until_recheck_passes(store: Store) -> None:
    area = planned(store)
    verdict = area.record_check(check(unit_match=False), at=at(10), actor=ACTOR)
    assert not verdict.passed
    assert area.get_episode("EP-1").status is adm.EpisodeStatus.CHECKING
    assert not area.standing("EP-1", at=at(10)).ok
    refused("administration_unit_identity_mismatch",
            lambda: area.start("EP-1", "EV-1", at=at(15), actor=ACTOR))
    area.record_check(check("CHK-2", 12), at=at(12), actor=ACTOR)
    refused("administration_baseline_vitals_missing",
            lambda: area.start("EP-1", "EV-1", at=at(15), actor=ACTOR))
    area.record_vitals(vitals("OBS-1", mon.VitalsPhase.BASELINE, 13), at=at(13), actor=ACTOR)
    refused("administration_event_out_of_order",
            lambda: area.start("EP-1", "EV-1", at=at(11), actor=ACTOR))
    assert area.start("EP-1", "EV-1", at=at(15), actor=ACTOR).started_at == at(15)
    refused("invalid_administration_transition",
            lambda: area.record_check(check("CHK-3", 20), at=at(20), actor=ACTOR))


def test_store_refusals_duplicates_and_listing(store: Store) -> None:
    area = planned(store)
    refused("duplicate_administration_episode",
            lambda: area.plan(episode(), at=T0, actor=ACTOR))
    refused("administration_episode_not_found", lambda: area.get_episode("EP-9"))
    refused("administration_episode_not_found", lambda: area.checks("EP-9"))
    refused("blank_actor", lambda: area.plan(episode("EP-2"), at=T0, actor=" "))
    area.record_check(check(), at=at(10), actor=ACTOR)
    refused("duplicate_administration_check",
            lambda: area.record_check(check(), at=at(11), actor=ACTOR))
    area.plan(episode("EP-2", patient_ref="PAT-2"), at=T0, actor=ACTOR)
    assert [i.episode_id for i in area.list_episodes()] == ["EP-1", "EP-2"]
    assert [i.episode_id for i in area.list_episodes(
        status=adm.EpisodeStatus.PLANNED)] == ["EP-2"]
    assert [i.episode_id for i in area.list_episodes(patient_ref="PAT-9")] == ["EP-1"]
    refused("bad_page", lambda: area.list_episodes(limit=0))


def test_move_guards_volume_moment_and_completion(store: Store) -> None:
    area = running(store)
    refused("blank_reason", lambda: area.interrupt(
        "EP-1", "EV-2", at=at(45), infused_ml=100, reason=" ", actor=ACTOR))
    refused("administration_infused_exceeds_prescribed", lambda: area.interrupt(
        "EP-1", "EV-2", at=at(45), infused_ml=281, reason="pause", actor=ACTOR))
    area.interrupt("EP-1", "EV-2", at=at(45), infused_ml=100, reason="pause", actor=ACTOR)
    refused("duplicate_administration_event", lambda: area.resume(
        "EP-1", "EV-2", at=at(50), actor=ACTOR))
    refused("administration_event_out_of_order", lambda: area.resume(
        "EP-1", "EV-3", at=at(40), actor=ACTOR))
    area.resume("EP-1", "EV-3", at=at(50), actor=ACTOR)
    refused("administration_infused_volume_decreased", lambda: area.complete(
        "EP-1", "EV-4", at=at(60), infused_ml=90, actor=ACTOR))
    refused("administration_incomplete_volume", lambda: area.complete(
        "EP-1", "EV-4", at=at(60), infused_ml=200, actor=ACTOR))
    refused("invalid_administration_transition", lambda: area.resume(
        "EP-1", "EV-4", at=at(60), actor=ACTOR))


def test_abandon_accounts_wastage_and_resume_past_max_blocked(store: Store) -> None:
    area = running(store)
    area.interrupt("EP-1", "EV-2", at=at(45), infused_ml=100, reason="reaction?",
                   actor=ACTOR)
    # Wall clock from the 09:15 start passes 240 minutes at 13:15.
    refused("administration_max_duration_exceeded",
            lambda: area.resume("EP-1", "EV-3", at=at(256), actor=ACTOR))
    gone = area.abandon("EP-1", "EV-3", at=at(256), infused_ml=100,
                        wastage=adm.WastageReason.MAX_DURATION_EXCEEDED, actor=ACTOR)
    assert gone.wastage_reason == "max_duration_exceeded"
    standing = area.standing("EP-1", at=at(260))
    assert standing.duration.breached and not standing.ok
    assert (standing.volume.infused_ml, standing.volume.wastage_ml) == (100, 180)
    refused("invalid_administration_transition", lambda: area.abandon(
        "EP-1", "EV-4", at=at(260), infused_ml=100,
        wastage=adm.WastageReason.CLINICAL_DECISION, actor=ACTOR))


def test_vitals_phase_guards_and_suspect_verdict(store: Store) -> None:
    area = planned(store)
    refused("administration_vitals_before_plan", lambda: area.record_vitals(
        vitals("OBS-0", mon.VitalsPhase.BASELINE, -5), at=at(-5), actor=ACTOR))
    refused("administration_vitals_not_running", lambda: area.record_vitals(
        vitals("OBS-0", mon.VitalsPhase.FIFTEEN_MINUTE, 5), at=at(5), actor=ACTOR))
    refused("administration_completion_vitals_early", lambda: area.record_vitals(
        vitals("OBS-0", mon.VitalsPhase.COMPLETION, 5), at=at(5), actor=ACTOR))
    assert area.record_vitals(vitals("OBS-1", mon.VitalsPhase.BASELINE, 5),
                              at=at(5), actor=ACTOR) is None
    refused("duplicate_administration_vitals", lambda: area.record_vitals(
        vitals("OBS-1", mon.VitalsPhase.HOURLY, 6), at=at(6), actor=ACTOR))
    refused("administration_duplicate_vitals_phase", lambda: area.record_vitals(
        vitals("OBS-2", mon.VitalsPhase.BASELINE, 6), at=at(6), actor=ACTOR))
    area.record_check(check(), at=at(10), actor=ACTOR)
    area.start("EP-1", "EV-1", at=at(15), actor=ACTOR)
    refused("administration_baseline_after_start", lambda: area.record_vitals(
        vitals("OBS-9", mon.VitalsPhase.BASELINE, 20), at=at(20), actor=ACTOR))
    verdict = area.record_vitals(
        vitals("OBS-2", mon.VitalsPhase.FIFTEEN_MINUTE, 30, temperature_tenths_c=382),
        at=at(30), actor=ACTOR)
    assert verdict is not None and verdict.reaction_suspected
    standing = area.standing("EP-1", at=at(150))
    assert not standing.ok and standing.schedule.hourly_due == 2
    assert "administration_hourly_vitals_missing" in standing.schedule.reason_codes
    assert standing.vitals is not None and standing.vitals.reaction_suspected
