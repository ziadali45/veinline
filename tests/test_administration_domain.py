"""Administration domain: check verdicts, clocks, vitals, volume."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline import administration as adm
from veinline import administration_monitoring as mon
from veinline.blood import ComponentType

T0 = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def episode(**changes: object) -> adm.Episode:
    values: dict[str, object] = {
        "episode_id": "EP-1", "patient_ref": "PAT-9", "unit_id": "U-100",
        "component_type": ComponentType.RED_CELLS, "indication": "anaemia",
        "prescribed_volume_ml": 280, "prescribed_rate_ml_hr": 400,
        "consent_confirmed": True, "planned_at": T0}
    values.update(changes)
    return adm.Episode(**values)  # type: ignore[arg-type]


def check(**changes: object) -> adm.BedsideCheck:
    values: dict[str, object] = {
        "check_id": "CHK-1", "episode_id": "EP-1", "checker_one": "nurse-1",
        "checker_two": "nurse-2", "unit_match": True, "patient_match": True,
        "checked_at": at(10)}
    values.update(changes)
    return adm.BedsideCheck(**values)  # type: ignore[arg-type]


def event(kind: adm.EventKind, minutes: int, infused: int = 0) -> adm.AdministrationEvent:
    return adm.AdministrationEvent(event_id=f"EV-{minutes}", episode_id="EP-1", kind=kind,
                                   occurred_at=at(minutes), infused_volume_ml=infused)


def vitals(phase: mon.VitalsPhase = mon.VitalsPhase.BASELINE, minutes: int = 5,
           **changes: object) -> mon.VitalsObservation:
    values: dict[str, object] = {
        "observation_id": f"OBS-{minutes}", "episode_id": "EP-1", "phase": phase,
        "observed_at": at(minutes), "temperature_tenths_c": 365, "pulse_bpm": 72,
        "systolic_mmhg": 120, "diastolic_mmhg": 80}
    values.update(changes)
    return mon.VitalsObservation(**values)  # type: ignore[arg-type]


def test_validate_episode_exact_and_refusals() -> None:
    cleaned = adm.validate_episode(episode(indication="  anaemia "))
    assert cleaned.indication == "anaemia" and cleaned.status is adm.EpisodeStatus.PLANNED
    refused("administration_consent_not_confirmed",
            lambda: adm.validate_episode(episode(consent_confirmed=False)))
    refused("administration_volume_out_of_range",
            lambda: adm.validate_episode(episode(prescribed_volume_ml=4)))
    refused("administration_rate_out_of_range",
            lambda: adm.validate_episode(episode(prescribed_rate_ml_hr=1001)))
    # 300ml of platelets at 200ml/hr needs 90 minutes; the max is 60.
    refused("administration_prescribed_rate_too_slow",
            lambda: adm.validate_episode(episode(
                component_type=ComponentType.PLATELETS, prescribed_volume_ml=300,
                prescribed_rate_ml_hr=200)))
    refused("blank_indication", lambda: adm.validate_episode(episode(indication=" ")))
    refused("invalid_episode_id", lambda: adm.validate_episode(episode(episode_id="EP 1")))
    assert adm.MAX_DURATION_MINUTES[ComponentType.RED_CELLS] == 240
    assert adm.MAX_DURATION_MINUTES[ComponentType.PLATELETS] == 60
    assert adm.MAX_DURATION_MINUTES[ComponentType.CRYOPRECIPITATE] == 60


def test_bedside_check_verdicts_exact() -> None:
    assert adm.assess_check(check()).passed
    assert adm.assess_check(check()).reason_codes == ()
    same = adm.assess_check(check(checker_two="nurse-1"))
    assert same.reason_codes == ("administration_checkers_not_distinct",)
    unit = adm.assess_check(check(unit_match=False))
    assert unit.reason_codes == ("administration_unit_identity_mismatch",)
    patient = adm.assess_check(check(patient_match=False))
    assert patient.reason_codes == ("administration_patient_identity_mismatch",)
    all_bad = adm.assess_check(check(checker_two="nurse-1", unit_match=False,
                                     patient_match=False))
    assert not all_bad.passed and len(all_bad.reason_codes) == 3


def test_transitions_and_start_gate() -> None:
    checking = adm.moved(episode(), adm.EpisodeStatus.CHECKING)
    running = adm.moved(checking, adm.EpisodeStatus.RUNNING)
    paused = adm.moved(running, adm.EpisodeStatus.INTERRUPTED)
    assert adm.moved(paused, adm.EpisodeStatus.RUNNING).status is adm.EpisodeStatus.RUNNING
    assert adm.EpisodeStatus.COMPLETED.is_terminal
    assert not adm.EpisodeStatus.RUNNING.is_terminal
    refused("invalid_administration_transition",
            lambda: adm.moved(episode(), adm.EpisodeStatus.RUNNING))
    refused("invalid_administration_transition",
            lambda: adm.moved(episode(status=adm.EpisodeStatus.COMPLETED),
                              adm.EpisodeStatus.RUNNING))
    refused("invalid_administration_transition",
            lambda: adm.require_startable(episode(), adm.assess_check(check())))
    refused("administration_check_missing",
            lambda: adm.require_startable(checking, None))
    refused("administration_unit_identity_mismatch",
            lambda: adm.require_startable(checking, adm.assess_check(check(unit_match=False))))
    adm.require_startable(checking, adm.assess_check(check()))


def test_infusion_clock_excludes_interruptions() -> None:
    events = (event(adm.EventKind.STARTED, 15), event(adm.EventKind.INTERRUPTED, 45, 100),
              event(adm.EventKind.RESUMED, 75, 100), event(adm.EventKind.COMPLETED, 105, 280))
    assert adm.infusion_minutes(events) == 60
    open_events = events[:1]
    assert adm.infusion_minutes(open_events) == 0
    assert adm.infusion_minutes(open_events, at=at(60)) == 45
    assert adm.infusion_minutes(()) == 0
    refused("administration_event_out_of_order",
            lambda: adm.infusion_minutes((event(adm.EventKind.STARTED, 15),
                                          event(adm.EventKind.INTERRUPTED, 10))))


def test_duration_verdict_both_clocks_and_breach() -> None:
    planned = adm.duration_verdict(episode(), (), at=at(30))
    assert (planned.wall_minutes, planned.remaining_minutes, planned.breached) == (0, 240, False)
    running = episode(status=adm.EpisodeStatus.RUNNING, started_at=at(15))
    events = (event(adm.EventKind.STARTED, 15), event(adm.EventKind.INTERRUPTED, 45, 100))
    within = adm.duration_verdict(running, events, at=at(135))
    assert (within.infusion_minutes, within.wall_minutes) == (30, 120)
    assert within.remaining_minutes == 120 and not within.breached
    breached = adm.duration_verdict(running, events, at=at(256))
    assert breached.breached and breached.remaining_minutes == 0
    assert breached.reason_codes == ("administration_max_duration_exceeded",)
    platelets = episode(component_type=ComponentType.PLATELETS,
                        status=adm.EpisodeStatus.COMPLETED, started_at=at(15), ended_at=at(76))
    late = adm.duration_verdict(platelets, (), at=at(500))
    assert late.wall_minutes == 61 and late.max_minutes == 60 and late.breached


def test_vitals_validation_and_exact_temperature() -> None:
    seen = mon.validate_vitals(vitals())
    assert seen.temperature_c == Fraction(73, 2)
    assert mon.VitalsPhase.BASELINE.is_singleton
    assert not mon.VitalsPhase.HOURLY.is_singleton
    for changes, code in [
            ({"temperature_tenths_c": 299}, "administration_temperature_out_of_range"),
            ({"pulse_bpm": 251}, "administration_pulse_out_of_range"),
            ({"systolic_mmhg": 301}, "administration_systolic_out_of_range"),
            ({"diastolic_mmhg": 19}, "administration_diastolic_out_of_range"),
            ({"systolic_mmhg": 80}, "administration_blood_pressure_inverted")]:
        refused(code, lambda c=changes: mon.validate_vitals(vitals(**c)))


def test_vitals_verdicts_against_baseline() -> None:
    calm = mon.assess_vitals(vitals(), vitals(mon.VitalsPhase.FIFTEEN_MINUTE, 30,
                                              temperature_tenths_c=366, pulse_bpm=74))
    assert calm.reason_codes == () and not calm.reaction_suspected
    assert (calm.temperature_delta_tenths, calm.pulse_delta_bpm) == (1, 2)
    suspect = mon.assess_vitals(vitals(), vitals(mon.VitalsPhase.HOURLY, 75,
                                                 temperature_tenths_c=380, pulse_bpm=125,
                                                 systolic_mmhg=85, diastolic_mmhg=60))
    assert suspect.reaction_suspected
    assert suspect.reason_codes == (
        "administration_temperature_reaction_suspect", "administration_pulse_rise_suspect",
        "administration_new_tachycardia", "administration_systolic_fall_suspect",
        "administration_new_hypotension")
    assert suspect.systolic_delta_mmhg == -35 and suspect.diastolic_delta_mmhg == -20
    rise = mon.assess_vitals(vitals(temperature_tenths_c=360),
                             vitals(mon.VitalsPhase.HOURLY, 75, temperature_tenths_c=370))
    assert rise.reason_codes == ("administration_temperature_rise",)
    assert not rise.reaction_suspected
    fever = mon.assess_vitals(vitals(temperature_tenths_c=375),
                              vitals(mon.VitalsPhase.HOURLY, 75, temperature_tenths_c=380))
    assert fever.reason_codes == ("administration_new_fever",)
    # Already febrile, tachycardic, hypotensive at baseline: no *new* codes.
    sick = vitals(temperature_tenths_c=385, pulse_bpm=130, systolic_mmhg=85,
                  diastolic_mmhg=60)
    same = mon.assess_vitals(sick, vitals(mon.VitalsPhase.HOURLY, 75,
                                          temperature_tenths_c=386, pulse_bpm=131,
                                          systolic_mmhg=86, diastolic_mmhg=61))
    assert same.reason_codes == ()


def test_schedule_verdict_names_missing_sets() -> None:
    assert mon.schedule_verdict(episode(), (vitals(),), at=at(5)).complete
    missing = mon.schedule_verdict(episode(), (), at=at(5))
    assert missing.reason_codes == ("administration_baseline_vitals_missing",)
    running = episode(status=adm.EpisodeStatus.RUNNING, started_at=at(15))
    late_base = mon.schedule_verdict(running, (vitals(minutes=20),), at=at(20))
    assert "administration_baseline_vitals_late" in late_base.reason_codes
    due = mon.schedule_verdict(running, (vitals(),), at=at(150))
    assert due.hourly_due == 2 and due.hourly_recorded == 0 and not due.complete
    assert due.reason_codes == ("administration_fifteen_minute_vitals_missing",
                                "administration_hourly_vitals_missing")
    done = episode(status=adm.EpisodeStatus.COMPLETED, started_at=at(15), ended_at=at(60))
    observed = (vitals(), vitals(mon.VitalsPhase.FIFTEEN_MINUTE, 30),
                vitals(mon.VitalsPhase.COMPLETION, 65))
    assert mon.schedule_verdict(done, observed, at=at(65)).complete
    no_completion = mon.schedule_verdict(done, observed[:2], at=at(65))
    assert no_completion.reason_codes == ("administration_completion_vitals_missing",)


def test_volume_account_exact_rate_and_wastage() -> None:
    done = episode(status=adm.EpisodeStatus.COMPLETED, infused_volume_ml=280)
    account = mon.volume_account(done, minutes=45)
    assert (account.residual_ml, account.wastage_ml) == (0, 0)
    assert account.actual_rate_ml_hr == Fraction(1120, 3) and account.reason_codes == ()
    fast = mon.volume_account(done, minutes=30)
    assert fast.reason_codes == ("administration_rate_above_prescribed",)
    slow = mon.volume_account(episode(infused_volume_ml=100), minutes=60)
    assert slow.actual_rate_ml_hr == 100
    assert slow.reason_codes == ("administration_rate_below_prescribed",)
    abandoned = mon.volume_account(
        episode(status=adm.EpisodeStatus.ABANDONED, infused_volume_ml=100), minutes=15)
    assert (abandoned.residual_ml, abandoned.wastage_ml) == (180, 180)
    assert mon.actual_rate_ml_hr(100, 0) is None
    assert mon.volume_account(episode(), minutes=30).reason_codes == ()
    refused("administration_infused_exceeds_prescribed",
            lambda: mon.volume_account(episode(infused_volume_ml=281), minutes=30))
    with pytest.raises(Exception) as caught:
        adm.WastageReason.parse("dropped_it")
    assert getattr(caught.value, "code", "") == "unknown_wastage_reason"
