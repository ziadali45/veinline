"""Bedside administration commands: plan to standing.

``plan`` prescribes one unit for one patient (consent must be
affirmed), ``check`` records the two-person bedside identity check
(exit 1 when it does not pass, and a later ``start`` is blocked by
the same code), ``start``/``interrupt``/``resume``/``complete``/
``abandon`` move the episode, ``vitals`` records one scheduled
observation set (exit 1 on any reaction-suspect or warning code),
and ``standing`` re-judges clocks, schedule, vitals, and volume
live (exit 1 while anything needs attention). Bad input exits 2.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from typing import TextIO

from veinline import administration as adm
from veinline import administration_monitoring as mon
from veinline.administration_store import AdministrationStore, Standing
from veinline.blood import ComponentType
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store

_WASTAGE = ", ".join(item.value for item in adm.WastageReason)
_PHASES = ", ".join(item.value for item in mon.VitalsPhase)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "administration", "bedside transfusion administration")
    plan = commands.add_parser("plan", help="prescribe one unit for one patient")
    plan.add_argument("episode_id")
    cli.add_patient_ref_argument(plan)
    plan.add_argument("--unit", required=True, help="unit identifier on the label")
    cli.add_component_type_argument(plan, required=True)
    plan.add_argument("--indication", required=True, help="clinical indication")
    plan.add_argument("--volume-ml", type=int, required=True, help="prescribed volume, ml")
    plan.add_argument("--rate-ml-hr", type=int, required=True, help="prescribed rate, ml/hr")
    plan.add_argument("--consent-confirmed", action="store_true",
                      help="transfusion consent confirmed with the patient")
    cli.add_mutation_arguments(plan)
    check = commands.add_parser("check", help="two-person bedside check; exit 1 if not passed")
    check.add_argument("episode_id")
    check.add_argument("check_id")
    check.add_argument("--checker-one", required=True, help="first checker identifier")
    check.add_argument("--checker-two", required=True, help="second checker identifier")
    check.add_argument("--unit-match", action="store_true",
                       help="unit label matches the prescription")
    check.add_argument("--patient-match", action="store_true",
                       help="patient identity matches the prescription")
    cli.add_mutation_arguments(check)
    _register_moves(commands)


def _register_moves(commands: cli.SubParsers) -> None:
    for verb, help_text in (("start", "start the infusion"), ("resume", "resume after a pause")):
        move = commands.add_parser(verb, help=help_text)
        move.add_argument("episode_id")
        move.add_argument("event_id")
        cli.add_mutation_arguments(move)
    interrupt = commands.add_parser("interrupt", help="pause the infusion with a reason")
    interrupt.add_argument("episode_id")
    interrupt.add_argument("event_id")
    interrupt.add_argument("--infused-ml", type=int, required=True, help="volume infused so far")
    interrupt.add_argument("--reason", required=True, help="why the infusion paused")
    cli.add_mutation_arguments(interrupt)
    complete = commands.add_parser("complete", help="finish at the prescribed volume")
    complete.add_argument("episode_id")
    complete.add_argument("event_id")
    complete.add_argument("--infused-ml", type=int, required=True, help="volume infused, ml")
    cli.add_mutation_arguments(complete)
    abandon = commands.add_parser("abandon", help="abandon with a wastage reason")
    abandon.add_argument("episode_id")
    abandon.add_argument("event_id")
    abandon.add_argument("--infused-ml", type=int, required=True, help="volume infused, ml")
    abandon.add_argument("--wastage-reason", required=True, help=_WASTAGE)
    cli.add_mutation_arguments(abandon)
    vitals = commands.add_parser("vitals", help="record observations; exit 1 on suspect codes")
    vitals.add_argument("episode_id")
    vitals.add_argument("observation_id")
    vitals.add_argument("--phase", required=True, help=_PHASES)
    vitals.add_argument("--temperature-c", required=True, help="temperature, e.g. 36.5")
    vitals.add_argument("--pulse", type=int, required=True, help="pulse, beats per minute")
    vitals.add_argument("--systolic", type=int, required=True, help="systolic mmHg")
    vitals.add_argument("--diastolic", type=int, required=True, help="diastolic mmHg")
    cli.add_mutation_arguments(vitals)
    standing = commands.add_parser("standing", help="judge the episode; exit 1 if attention")
    standing.add_argument("episode_id")
    cli.add_at_argument(standing)
    listing = commands.add_parser("list", help="list administration episodes")
    listing.add_argument("--status", default=None, help="planned, checking, running, ...")
    cli.add_patient_argument(listing)
    cli.add_page_arguments(listing)


def _episode_text(episode: adm.Episode) -> str:
    return (f"{episode.episode_id}\t{episode.patient_ref}\tunit {episode.unit_id}"
            f"\t{episode.component_type.value}\t{episode.status.value}"
            f"\tinfused {episode.infused_volume_ml}/{episode.prescribed_volume_ml}ml")


def _emit_episode(args: argparse.Namespace, episode: adm.Episode, out: TextIO) -> int:
    return cli.emit(args, {"episode": render_values(episode)}, _episode_text(episode), out)


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    episode = adm.Episode(
        episode_id=args.episode_id, patient_ref=args.ref, unit_id=args.unit,
        component_type=ComponentType.parse(args.component_type), indication=args.indication,
        prescribed_volume_ml=args.volume_ml, prescribed_rate_ml_hr=args.rate_ml_hr,
        consent_confirmed=args.consent_confirmed, planned_at=at, actor=args.actor,
        notes=args.notes)
    stored = AdministrationStore(store).plan(episode, at=at, actor=args.actor)
    return _emit_episode(args, stored, out)


def _check(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    check = adm.BedsideCheck(
        check_id=args.check_id, episode_id=args.episode_id, checker_one=args.checker_one,
        checker_two=args.checker_two, unit_match=args.unit_match,
        patient_match=args.patient_match, checked_at=at, actor=args.actor, notes=args.notes)
    verdict = AdministrationStore(store).record_check(check, at=at, actor=args.actor)
    payload = {"check": render_values(check), "passed": verdict.passed,
               "reason_codes": list(verdict.reason_codes)}
    text = (f"{args.episode_id}\tcheck {args.check_id}\tpassed {verdict.passed}"
            f"\treasons {','.join(verdict.reason_codes) or '-'}")
    return cli.emit_verdict(args, payload, text, out, ok=verdict.passed)


def _start(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episode = AdministrationStore(store).start(
        args.episode_id, args.event_id, at=cli.at_moment(args), actor=args.actor,
        notes=args.notes)
    return _emit_episode(args, episode, out)


def _resume(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episode = AdministrationStore(store).resume(
        args.episode_id, args.event_id, at=cli.at_moment(args), actor=args.actor,
        notes=args.notes)
    return _emit_episode(args, episode, out)


def _interrupt(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episode = AdministrationStore(store).interrupt(
        args.episode_id, args.event_id, at=cli.at_moment(args), infused_ml=args.infused_ml,
        reason=args.reason, actor=args.actor, notes=args.notes)
    return _emit_episode(args, episode, out)


def _complete(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episode = AdministrationStore(store).complete(
        args.episode_id, args.event_id, at=cli.at_moment(args), infused_ml=args.infused_ml,
        actor=args.actor, notes=args.notes)
    return _emit_episode(args, episode, out)


def _abandon(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episode = AdministrationStore(store).abandon(
        args.episode_id, args.event_id, at=cli.at_moment(args), infused_ml=args.infused_ml,
        wastage=adm.WastageReason.parse(args.wastage_reason), actor=args.actor,
        notes=args.notes)
    return _emit_episode(args, episode, out)


def _temperature_tenths(text: str) -> int:
    try:
        degrees = Decimal(text.strip())
    except InvalidOperation:
        reject(f"temperature {text!r} is not a number of degrees", "bad_temperature")
    tenths = degrees * 10
    if not degrees.is_finite() or tenths != tenths.to_integral_value():
        reject(f"temperature {text!r} is not exact to a tenth of a degree", "bad_temperature")
    return int(tenths)


def _vitals(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    observation = mon.VitalsObservation(
        observation_id=args.observation_id, episode_id=args.episode_id,
        phase=mon.VitalsPhase.parse(args.phase), observed_at=at,
        temperature_tenths_c=_temperature_tenths(args.temperature_c), pulse_bpm=args.pulse,
        systolic_mmhg=args.systolic, diastolic_mmhg=args.diastolic, actor=args.actor,
        notes=args.notes)
    verdict = AdministrationStore(store).record_vitals(observation, at=at, actor=args.actor)
    payload: dict[str, object] = {"vitals": render_values(observation),
                                  "verdict": render_values(verdict) if verdict else None}
    codes = verdict.reason_codes if verdict else ()
    text = (f"{args.episode_id}\t{args.phase}\ttemp {args.temperature_c} pulse {args.pulse}"
            f"\tbp {args.systolic}/{args.diastolic}\treasons {','.join(codes) or '-'}")
    return cli.emit_verdict(args, payload, text, out, ok=not codes)


def _standing_payload(standing: Standing) -> dict[str, object]:
    return {
        "episode": render_values(standing.episode), "ok": standing.ok,
        "check": render_values(standing.check) if standing.check else None,
        "duration": render_values(standing.duration),
        "schedule": render_values(standing.schedule),
        "vitals": render_values(standing.vitals) if standing.vitals else None,
        "volume": {**render_values(standing.volume),
                   "actual_rate_ml_hr": cli.decimal_fraction_payload(
                       standing.volume.actual_rate_ml_hr)},
    }


def _standing(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    standing = AdministrationStore(store).standing(args.episode_id, at=cli.at_moment(args))
    duration, volume = standing.duration, standing.volume
    codes = (duration.reason_codes + standing.schedule.reason_codes
             + volume.reason_codes
             + (standing.vitals.reason_codes if standing.vitals else ())
             + (standing.check.reason_codes
                if standing.check and not standing.check.passed else ()))
    text = (f"{_episode_text(standing.episode)}\tinfusion {duration.infusion_minutes}min"
            f"\twall {duration.wall_minutes}/{duration.max_minutes}min"
            f"\tresidual {volume.residual_ml}ml\twastage {volume.wastage_ml}ml"
            f"\tok {standing.ok}\treasons {','.join(codes) or '-'}")
    return cli.emit_verdict(args, _standing_payload(standing), text, out, ok=standing.ok)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    episodes = AdministrationStore(store).list_episodes(
        status=cli.parse_or_none(adm.EpisodeStatus, args.status), patient_ref=args.patient,
        **cli.page_kwargs(args))
    return cli.emit_listing(args, "episodes", [render_values(item) for item in episodes],
                            [_episode_text(item) for item in episodes], "no episodes", out=out)


AREA = cli.DbArea("administration", register, cli.area_run(
    {"plan": _plan, "check": _check, "start": _start, "interrupt": _interrupt,
     "resume": _resume, "complete": _complete, "abandon": _abandon, "vitals": _vitals,
     "standing": _standing, "list": _list}, "administration_command"))
