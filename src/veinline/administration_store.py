"""Persistence for bedside administration: audited writes, episode
and history together, standing derived live in four queries.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from veinline import administration as adm
from veinline import administration_monitoring as mon
from veinline.failures import block, reject
from veinline.records import RecordT, render_values
from veinline.repository import Repository
from veinline.validation import cleaned_record, require_identifier, require_text, validate_page

_EPISODES = "administration_episodes"
_BASELINE = mon.VitalsPhase.BASELINE


def _baseline(rows: tuple[mon.VitalsObservation, ...]) -> mon.VitalsObservation | None:
    return next((i for i in rows if i.phase is _BASELINE), None)


@dataclass(frozen=True)
class Standing:
    episode: adm.Episode
    check: adm.CheckVerdict | None
    duration: adm.DurationVerdict
    schedule: mon.ScheduleVerdict
    vitals: mon.VitalsVerdict | None
    volume: mon.VolumeAccount
    ok: bool


class AdministrationStore(Repository):
    def plan(self, episode: adm.Episode, *, at: datetime, actor: str) -> adm.Episode:
        with self._write(actor, at) as recorder:
            checked = adm.validate_episode(replace(episode, actor=recorder))
            self._require_new(_EPISODES, checked.episode_id, "duplicate_administration_episode")
            self._insert(_EPISODES, checked)
            self._audit_event(recorder, "administration.planned", checked.episode_id,
                              f"{checked.patient_ref} unit {checked.unit_id} "
                              f"{checked.component_type.value} {checked.prescribed_volume_ml}ml"
                              f" at {checked.prescribed_rate_ml_hr}ml/hr")
        return checked

    def get_episode(self, episode_id: str) -> adm.Episode:
        code = "administration_episode_not_found"
        return self._get(_EPISODES, episode_id.strip(), code, adm.Episode)

    def list_episodes(self, *, status: adm.EpisodeStatus | None = None,
                      patient_ref: str | None = None, limit: int = 100, offset: int = 0
                      ) -> tuple[adm.Episode, ...]:
        validate_page(limit, offset)
        return self._page(_EPISODES, {"status": status, "patient_ref": patient_ref},
                          "planned_at, episode_id", adm.Episode, limit=limit, offset=offset)

    def _rows(self, table: str, record: type[RecordT], episode_id: str,
              order: str) -> tuple[RecordT, ...]:
        self.get_episode(episode_id)
        sql = f"SELECT * FROM {table} WHERE episode_id = ? ORDER BY {order}"
        return self._query_records(record, sql, (episode_id.strip(),))

    def checks(self, episode_id: str) -> tuple[adm.BedsideCheck, ...]:
        return self._rows("administration_checks", adm.BedsideCheck, episode_id,
                          "checked_at, check_id")

    def events(self, episode_id: str) -> tuple[adm.AdministrationEvent, ...]:
        return self._rows("administration_events", adm.AdministrationEvent, episode_id,
                          "occurred_at, event_id")

    def vitals(self, episode_id: str) -> tuple[mon.VitalsObservation, ...]:
        return self._rows("administration_vitals", mon.VitalsObservation, episode_id,
                          "observed_at, observation_id")

    def _save(self, episode: adm.Episode) -> None:
        values = render_values(episode, storage=True)
        keys = ("status", "started_at", "ended_at", "infused_volume_ml", "wastage_reason", "actor")
        self._update(_EPISODES, episode.episode_id, {key: values[key] for key in keys})

    def record_check(self, check: adm.BedsideCheck, *, at: datetime, actor: str
                     ) -> adm.CheckVerdict:
        with self._write(actor, at) as recorder:
            episode = self.get_episode(check.episode_id)
            if episode.status not in {adm.EpisodeStatus.PLANNED, adm.EpisodeStatus.CHECKING}:
                block(f"episode is {episode.status.value}; check closed",
                      "invalid_administration_transition")
            self._require_new("administration_checks", check.check_id.strip(),
                              "duplicate_administration_check")
            verdict = adm.assess_check(check)
            stored = cleaned_record(replace(check, actor=recorder), check_id=require_identifier,
                                    episode_id=require_identifier,
                                    checker_one=require_identifier, checker_two=require_identifier)
            self._insert("administration_checks", stored)
            if episode.status is adm.EpisodeStatus.PLANNED:
                self._save(adm.moved(episode, adm.EpisodeStatus.CHECKING, actor=recorder))
            self._audit_event(recorder, "administration.checked", episode.episode_id,
                              f"check {stored.check_id} by {stored.checker_one} and "
                              f"{stored.checker_two} passed {verdict.passed} reasons "
                              f"{','.join(verdict.reason_codes) or '-'}")
        return verdict

    def _record_event(self, episode: adm.Episode, event_id: str, kind: adm.EventKind, *,
                      at: datetime, infused_ml: int, reason: str, recorder: str, notes: str
                      ) -> adm.AdministrationEvent:
        self._require_new("administration_events", event_id.strip(),
                          "duplicate_administration_event")
        event = adm.AdministrationEvent(
            event_id=require_identifier(event_id, "event_id"), episode_id=episode.episode_id,
            kind=kind, occurred_at=at, infused_volume_ml=infused_ml, reason=reason.strip(),
            actor=recorder, notes=notes.strip())
        self._insert("administration_events", event)
        self._audit_event(recorder, f"administration.{kind.value}", episode.episode_id,
                          f"event {event.event_id} infused {infused_ml}ml"
                          + (f" reason {event.reason}" if event.reason else ""))
        return event

    def _guard_volume(self, episode: adm.Episode, infused_ml: int) -> None:
        if infused_ml < episode.infused_volume_ml:
            reject(f"infused volume fell {episode.infused_volume_ml}ml to {infused_ml}ml",
                   "administration_infused_volume_decreased")
        if infused_ml > episode.prescribed_volume_ml:
            reject(f"infused {infused_ml}ml exceeds prescribed {episode.prescribed_volume_ml}ml",
                   "administration_infused_exceeds_prescribed")

    def _guard_moment(self, episode: adm.Episode, at: datetime
                      ) -> tuple[adm.AdministrationEvent, ...]:
        events = self.events(episode.episode_id)
        if events and at < events[-1].occurred_at:
            reject("event precedes the previous event", "administration_event_out_of_order")
        return events

    def start(self, episode_id: str, event_id: str, *, at: datetime, actor: str,
              notes: str = "") -> adm.Episode:
        with self._write(actor, at) as recorder:
            episode = self.get_episode(episode_id)
            recorded = self.checks(episode_id)
            verdict = adm.assess_check(recorded[-1]) if recorded else None
            adm.require_startable(episode, verdict)
            if _baseline(self.vitals(episode_id)) is None:
                block("baseline vitals required first", "administration_baseline_vitals_missing")
            if recorded and at < recorded[-1].checked_at:
                reject("start precedes the check", "administration_event_out_of_order")
            started = adm.moved(episode, adm.EpisodeStatus.RUNNING, started_at=at,
                                infused_volume_ml=0, actor=recorder)
            self._record_event(started, event_id, adm.EventKind.STARTED, at=at, infused_ml=0,
                               reason="", recorder=recorder, notes=notes)
            self._save(started)
        return started

    def _move(self, episode_id: str, event_id: str, kind: adm.EventKind,
              target: adm.EpisodeStatus, *, at: datetime, infused_ml: int, reason: str,
              actor: str, notes: str, **changes: object) -> adm.Episode:
        with self._write(actor, at) as recorder:
            episode = self.get_episode(episode_id)
            events = self._guard_moment(episode, at)
            self._guard_volume(episode, infused_ml)
            if kind is adm.EventKind.RESUMED and adm.duration_verdict(episode, events,
                                                                      at=at).breached:
                block("maximum duration already exceeded; abandon, do not resume",
                      "administration_max_duration_exceeded")
            if kind is adm.EventKind.COMPLETED and infused_ml != episode.prescribed_volume_ml:
                block(f"completed at {infused_ml}ml of {episode.prescribed_volume_ml}ml",
                      "administration_incomplete_volume")
            moved = adm.moved(episode, target, infused_volume_ml=infused_ml,
                              actor=recorder, **changes)
            self._record_event(moved, event_id, kind, at=at, infused_ml=infused_ml,
                               reason=reason, recorder=recorder, notes=notes)
            self._save(moved)
        return moved

    def interrupt(self, episode_id: str, event_id: str, *, at: datetime, infused_ml: int,
                  reason: str, actor: str, notes: str = "") -> adm.Episode:
        return self._move(episode_id, event_id, adm.EventKind.INTERRUPTED,
                          adm.EpisodeStatus.INTERRUPTED, at=at, infused_ml=infused_ml,
                          reason=require_text(reason, "reason"), actor=actor, notes=notes)

    def resume(self, episode_id: str, event_id: str, *, at: datetime, actor: str,
               notes: str = "") -> adm.Episode:
        episode = self.get_episode(episode_id)
        return self._move(episode_id, event_id, adm.EventKind.RESUMED,
                          adm.EpisodeStatus.RUNNING, at=at,
                          infused_ml=episode.infused_volume_ml, reason="",
                          actor=actor, notes=notes)

    def complete(self, episode_id: str, event_id: str, *, at: datetime, infused_ml: int,
                 actor: str, notes: str = "") -> adm.Episode:
        return self._move(episode_id, event_id, adm.EventKind.COMPLETED,
                          adm.EpisodeStatus.COMPLETED, at=at, infused_ml=infused_ml,
                          reason="", actor=actor, notes=notes, ended_at=at)

    def abandon(self, episode_id: str, event_id: str, *, at: datetime, infused_ml: int,
                wastage: adm.WastageReason, actor: str, notes: str = "") -> adm.Episode:
        return self._move(episode_id, event_id, adm.EventKind.ABANDONED,
                          adm.EpisodeStatus.ABANDONED, at=at, infused_ml=infused_ml,
                          reason=wastage.value, actor=actor, notes=notes, ended_at=at,
                          wastage_reason=wastage.value)

    def record_vitals(self, observation: mon.VitalsObservation, *, at: datetime,
                      actor: str) -> mon.VitalsVerdict | None:
        with self._write(actor, at) as recorder:
            episode = self.get_episode(observation.episode_id)
            checked = mon.validate_vitals(replace(observation, actor=recorder))
            self._require_new("administration_vitals", checked.observation_id,
                              "duplicate_administration_vitals")
            recorded = self.vitals(episode.episode_id)
            self._guard_phase(episode, checked, recorded)
            self._insert("administration_vitals", checked)
            baseline = _baseline(recorded)
            verdict = mon.assess_vitals(baseline, checked) if baseline is not None else None
            self._audit_event(recorder, "administration.vitals", episode.episode_id,
                              f"{checked.phase.value} {checked.observation_id} temp "
                              f"{checked.temperature_c} pulse {checked.pulse_bpm} bp "
                              f"{checked.systolic_mmhg}/{checked.diastolic_mmhg} reasons "
                              f"{','.join(verdict.reason_codes) if verdict else '-'}")
        return verdict

    def _guard_phase(self, episode: adm.Episode, checked: mon.VitalsObservation,
                     recorded: tuple[mon.VitalsObservation, ...]) -> None:
        if checked.observed_at < episode.planned_at:
            reject("vitals precede the planned episode", "administration_vitals_before_plan")
        if checked.phase.is_singleton and any(i.phase is checked.phase for i in recorded):
            block(f"{checked.phase.value} vitals already recorded",
                  "administration_duplicate_vitals_phase")
        running = episode.status in {adm.EpisodeStatus.RUNNING, adm.EpisodeStatus.INTERRUPTED}
        if checked.phase is _BASELINE and episode.started_at is not None:
            block("baseline vitals must precede the start", "administration_baseline_after_start")
        if checked.phase in {mon.VitalsPhase.FIFTEEN_MINUTE,
                             mon.VitalsPhase.HOURLY} and not running:
            block(f"{checked.phase.value} vitals need a running episode",
                  "administration_vitals_not_running")
        if checked.phase is mon.VitalsPhase.COMPLETION and not episode.status.is_terminal:
            block("completion vitals need a terminal episode",
                  "administration_completion_vitals_early")

    def standing(self, episode_id: str, *, at: datetime) -> Standing:
        episode = self.get_episode(episode_id)
        recorded_checks = self.checks(episode_id)
        events, recorded_vitals = self.events(episode_id), self.vitals(episode_id)
        check = adm.assess_check(recorded_checks[-1]) if recorded_checks else None
        duration = adm.duration_verdict(episode, events, at=at)
        schedule = mon.schedule_verdict(episode, recorded_vitals, at=at)
        baseline = _baseline(recorded_vitals)
        latest = next((i for i in reversed(recorded_vitals) if i.phase is not _BASELINE), None)
        vitals = mon.assess_vitals(baseline, latest) if baseline and latest else None
        volume = mon.volume_account(episode, minutes=duration.infusion_minutes)
        ok = (not duration.breached and schedule.complete and not volume.reason_codes
              and (vitals is None or not vitals.reason_codes)
              and (check is None or check.passed or episode.started_at is not None))
        return Standing(episode, check, duration, schedule, vitals, volume, ok)
