"""Neonatal/paediatric commands: patients, volumes, aliquot sets.

``plan`` and ``reserve`` exit 1 with the full payload when no unit is
suitable — refusal counts included — so a scheduled check can alert
on the code while a human reads why. Invalid input exits 2 through
the typed error payload, as everywhere else.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import neonatal as neo
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.neonatal_store import Aliquot, NeonatalStore, PlanResult
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def _patient_line(patient: neo.NeonatalPatient) -> str:
    return (f"{patient.patient_ref}\t{patient.blood_group.value}\t{patient.weight_grams}g"
            f"\tborn {patient.date_of_birth.isoformat()}")


def _aliquot_line(aliquot: Aliquot) -> str:
    return (f"{aliquot.aliquot_id}\t{aliquot.unit_id}\t{aliquot.volume_ml}ml"
            f"\t{aliquot.status.value}\texpires {aliquot.expires_at.isoformat()}")


def _requirement_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--patient", required=True, help="registered patient reference")
    cli.add_component_type_argument(parser, default="red_cells")
    parser.add_argument("--aliquots", type=int, default=4, help="aliquots in the set")
    parser.add_argument("--requested-ml", type=int, default=None,
                        help="prescribed aliquot volume instead of the weight-based dose")
    parser.add_argument("--unit", default=None, help="plan from this unit only")
    parser.add_argument("--irradiated", action="store_true", help="require irradiated units")
    parser.add_argument("--cmv-negative", action="store_true", help="require CMV-negative")
    parser.add_argument("--max-age-days", type=int, default=None,
                        help="fresh-unit limit: collected within this many days")
    parser.add_argument("--antigen", action="append", default=[],
                        help="antigen the unit must lack, for example K (repeatable)")
    parser.add_argument("--open-system", action="store_true",
                        help="open-system aliquots: expiry shortens from opening")
    parser.add_argument("--shared", action="store_true",
                        help="not dedicated to this infant alone")
    cli.add_at_argument(parser)


def register(sub: cli.SubParsers) -> None:
    neonatal = sub.add_parser("neonatal", help="neonatal/paediatric aliquot services")
    commands = neonatal.add_subparsers(dest="neonatal_command", required=True)
    _register_patients(commands)
    _register_sets(commands)


def _register_patients(commands: cli.SubParsers) -> None:
    add = commands.add_parser("patient-add", help="register a neonatal/paediatric patient")
    add.add_argument("--ref", required=True, help="hospital patient reference, never a name")
    add.add_argument("--blood-group", required=True, help="for example O-")
    add.add_argument("--date-of-birth", required=True, help="ISO date, YYYY-MM-DD")
    add.add_argument("--weight-kg", required=True, help="exact weight, for example 2.5")
    cli.add_mutation_arguments(add)
    weight = commands.add_parser("patient-weight", help="record a patient's new weight")
    weight.add_argument("--patient", required=True)
    weight.add_argument("--weight-kg", required=True, help="exact weight, for example 2.8")
    cli.add_at_argument(weight)
    patients = commands.add_parser("patients", help="list registered patients")
    patients.add_argument("--blood-group", default=None)
    cli.add_page_arguments(patients)
    volume = commands.add_parser("volume", help="weight-based dose or exchange volume")
    volume.add_argument("--patient", default=None, help="registered patient reference")
    volume.add_argument("--weight-kg", default=None, help="exact weight, for example 2.5")
    cli.add_component_type_argument(volume, default="red_cells")
    volume.add_argument("--exchange", action="store_true", help="exchange-transfusion volume")
    volume.add_argument("--blood-volume-ml-per-kg", type=int, default=85)
    volume.add_argument("--exchange-volumes", default="2", help="blood volumes, e.g. 2 or 3/2")
def _register_sets(commands: cli.SubParsers) -> None:
    plan = commands.add_parser("plan", help="propose a dedicated aliquot set (read-only)")
    _requirement_arguments(plan)
    reserve = commands.add_parser("reserve", help="reserve a dedicated aliquot set")
    _requirement_arguments(reserve)
    reserve.add_argument("--id", default=None, help="set identifier (default NEO-<patient>-<n>)")
    cli.add_notes_argument(reserve)
    sets = commands.add_parser("sets", help="list dedicated aliquot sets")
    sets.add_argument("--patient", default=None)
    cli.add_page_arguments(sets)
    aliquots = commands.add_parser("aliquots", help="list aliquots, optionally per patient")
    aliquots.add_argument("--patient", default=None)
    aliquots.add_argument("--set", dest="set_id", default=None)
    aliquots.add_argument("--status", default=None, help="reserved, issued, or transfused")
    cli.add_page_arguments(aliquots)
    exposure = commands.add_parser("exposure", help="donor-exposure report for one infant")
    exposure.add_argument("--patient", required=True)
    cmv = commands.add_parser("cmv-record", help="record a unit's CMV flag")
    cmv.add_argument("--unit", required=True)
    cmv.add_argument("--result", required=True, help="negative or positive")
    cli.add_at_argument(cmv)
    issue = commands.add_parser("aliquot-issue", help="issue one reserved aliquot")
    issue.add_argument("aliquot_id")
    issue.add_argument("--issue-id", default=None, help="existing issue note naming the unit")
    cli.add_mutation_arguments(issue)
    transfuse = commands.add_parser("aliquot-transfuse", help="record an aliquot transfused")
    transfuse.add_argument("aliquot_id")
    transfuse.add_argument("--volume-ml", type=int, default=None)
    transfuse.add_argument("--transfusion-id", default=None, help="existing transfusion record")
    cli.add_mutation_arguments(transfuse)


def _requirements(args: argparse.Namespace) -> neo.NeonatalRequirements:
    return neo.NeonatalRequirements(irradiated=args.irradiated, cmv_negative=args.cmv_negative,
                                max_age_days=args.max_age_days,
                                required_antigens=tuple(args.antigen))


def _order_kwargs(args: argparse.Namespace) -> dict[str, object]:
    return {"at": cli.at_moment(args), "aliquot_count": args.aliquots,
            "requested_ml": args.requested_ml, "unit_id": args.unit,
            "dedicated": not args.shared, "closed_system": not args.open_system}


def _plan(store: Store, args: argparse.Namespace) -> PlanResult:
    return NeonatalStore(store).plan(args.patient, ComponentType.parse(args.component_type),
                                     _requirements(args), **_order_kwargs(args))  # type: ignore[arg-type]


def _plan_payload(result: PlanResult) -> dict[str, object]:
    order, chosen, plan = result.order, result.chosen, result.plan
    return {"suitable": result.suitable, "patient_ref": result.patient.patient_ref,
            "component_type": order.component_type.value, "age_days": order.age_days,
            "band": order.band, "aliquot_ml": order.aliquot_ml,
            "aliquot_count": order.aliquot_count,
            "exact_ml": cli.fraction_payload(order.calculation.exact_ml, decimal=True),
            "chosen_unit_id": chosen.unit_id if chosen else None,
            "donor_id": chosen.donor_id if chosen else None,
            "volumes_ml": list(plan.volumes_ml) if plan else [],
            "expires_at": plan.expires_at.isoformat() if plan else None,
            "remainder_ml": plan.remainder_ml if plan else None,
            "candidates_considered": result.candidates_considered,
            "refusals": [{"code": code, "count": count} for code, count in result.refusals]}


def _plan_text(result: PlanResult) -> str:
    order = result.order
    head = (f"{result.patient.patient_ref}\t{order.component_type.value}\t"
            f"{order.aliquot_count} x {order.aliquot_ml}ml")
    split = result.split()
    if split is None:
        reasons = ", ".join(f"{code} x{count}" for code, count in result.refusals)
        return f"{head}\tno suitable unit" + (f" ({reasons})" if reasons else "")
    chosen, plan = split
    return (f"{head}\tfrom {chosen.unit_id} (donor {chosen.donor_id or '-'})"
            f"\tremainder {plan.remainder_ml}ml\texpires {plan.expires_at.isoformat()}")


def _patient_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    patient = neo.NeonatalPatient(args.ref, BloodGroup.parse(args.blood_group),
                              parse_date(args.date_of_birth, "date_of_birth"),
                              neo.parse_weight_kg(args.weight_kg), cli.at_moment(args),
                              args.actor, args.notes)
    created = NeonatalStore(store).register_patient(patient, actor=args.actor)
    cli.log.info("neonatal.patient_registered", patient_ref=created.patient_ref, actor=args.actor)
    cli.emit_record(args, "patient", created, _patient_line(created), out)
    return 0


def _patient_weight(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    patient = NeonatalStore(store).update_weight(
        args.patient, neo.parse_weight_kg(args.weight_kg), actor=args.actor,
        at=cli.at_moment(args))
    cli.emit_record(args, "patient", patient, _patient_line(patient), out)
    return 0


def _patients(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    group = cli.parse_or_none(BloodGroup, args.blood_group)
    found = NeonatalStore(store).list_patients(blood_group=group, **cli.page_kwargs(args))
    cli.emit_records(args, "patients", found, _patient_line, "no patients found", out=out)
    return 0


def _weight_grams(args: argparse.Namespace, store: Store) -> int:
    if bool(args.patient) == bool(args.weight_kg):
        reject("give exactly one of --patient and --weight-kg", "volume_weight_required")
    if args.patient:
        return NeonatalStore(store).get_patient(args.patient).weight_grams
    return neo.parse_weight_kg(str(args.weight_kg))


def _volume(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    grams = _weight_grams(args, store)
    if args.exchange:
        try:
            volumes = Fraction(args.exchange_volumes)
        except (ValueError, ZeroDivisionError):
            reject(f"exchange volumes {args.exchange_volumes!r} is not a fraction",
                   "bad_exchange_volumes")
        result = neo.exchange_volume(grams, blood_volume_ml_per_kg=args.blood_volume_ml_per_kg,
                                 exchange_volumes=volumes)
        payload: dict[str, object] = {
            "weight_grams": grams, "blood_volume_ml_per_kg": result.blood_volume_ml_per_kg,
            "exchange_volumes": cli.fraction_payload(result.exchange_volumes),
            "blood_volume_ml": cli.fraction_payload(result.blood_volume_ml, decimal=True),
            "exact_ml": cli.fraction_payload(result.exact_ml, decimal=True),
            "exchange_ml": result.exchange_ml}
        text = (f"exchange {result.exchange_ml}ml for {grams}g "
                f"({result.exchange_volumes} x {result.blood_volume_ml}ml blood volume)")
    else:
        component = ComponentType.parse(args.component_type)
        dose = neo.dose_volume(component, grams)
        payload = {"component_type": component.value, "weight_grams": grams,
                   "ml_per_kg": dose.ml_per_kg,
                   "exact_ml": cli.fraction_payload(dose.exact_ml, decimal=True),
                   "dose_ml": dose.dose_ml}
        text = f"{component.value} dose {dose.dose_ml}ml for {grams}g ({dose.exact_ml}ml exact)"
    cli.emit(args, payload, text, out)
    return 0


def _plan_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = _plan(store, args)
    cli.emit(args, _plan_payload(result), _plan_text(result), out)
    return 0 if result.suitable else 1


def _reserve(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = NeonatalStore(store).reserve(
        args.patient, ComponentType.parse(args.component_type), _requirements(args),
        actor=args.actor, set_id=args.id, notes=args.notes,
        **_order_kwargs(args))  # type: ignore[arg-type]
    payload = _plan_payload(outcome.plan_result)
    if outcome.aliquot_set is None:
        cli.emit(args, payload, _plan_text(outcome.plan_result), out)
        return 1
    payload["set"] = render_values(outcome.aliquot_set)
    payload["aliquots"] = [render_values(aliquot) for aliquot in outcome.aliquots]
    lines = [_plan_text(outcome.plan_result),
             *(_aliquot_line(aliquot) for aliquot in outcome.aliquots)]
    cli.log.info("neonatal.reserved", set_id=outcome.aliquot_set.set_id, actor=args.actor)
    cli.emit(args, payload, "\n".join(lines), out)
    return 0


def _exposure(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = NeonatalStore(store).exposure(args.patient)
    donors = ",".join(report.exposed_donor_ids) or "none yet"
    text = (f"{report.patient_ref}\t{report.distinct_donors} donor(s) exposed ({donors})"
            f"\t{report.transfused_aliquots} transfused ({report.transfused_ml}ml)"
            f"\t{report.reserved_aliquots} reserved")
    cli.emit_record(args, "exposure", report, text, out)
    return 0


def _cmv_record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if args.result not in ("negative", "positive"):
        reject(f"CMV result {args.result!r}; expected negative or positive", "bad_cmv_result")
    result = NeonatalStore(store).record_cmv(args.unit, cmv_negative=args.result == "negative",
                                             actor=args.actor, at=cli.at_moment(args))
    text = f"{result.unit_id}\tcmv_{args.result}"
    cli.emit_record(args, "cmv", result, text, out)
    return 0


def _aliquot_issue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    aliquot = NeonatalStore(store).record_issue(args.aliquot_id, actor=args.actor,
                                                at=cli.at_moment(args), issue_id=args.issue_id,
                                                notes=args.notes)
    return _emit_aliquot(args, aliquot, out)


def _emit_aliquot(args: argparse.Namespace, aliquot: Aliquot, out: TextIO) -> int:
    cli.emit_record(args, "aliquot", aliquot, _aliquot_line(aliquot), out)
    return 0


def _aliquot_transfuse(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    aliquot = NeonatalStore(store).record_transfusion(
        args.aliquot_id, actor=args.actor, at=cli.at_moment(args), volume_ml=args.volume_ml,
        transfusion_id=args.transfusion_id, notes=args.notes)
    return _emit_aliquot(args, aliquot, out)


def _sets(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = NeonatalStore(store).list_sets(patient_ref=args.patient, **cli.page_kwargs(args))
    cli.emit_records(args, "sets", found,
                     lambda s: f"{s.set_id}\t{s.patient_ref}\t{s.aliquot_count} x {s.dose_ml}ml"
                               f"\tfrom {s.parent_unit_id}\t{s.status}",
                     "no aliquot sets found", out=out)
    return 0


def _aliquots(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    status = cli.parse_or_none(neo.AliquotStatus, args.status)
    found = NeonatalStore(store).list_aliquots(patient_ref=args.patient, set_id=args.set_id,
                                               status=status, **cli.page_kwargs(args))
    cli.emit_records(args, "aliquots", found, _aliquot_line, "no aliquots found", out=out)
    return 0


_HANDLERS = {"patient-add": _patient_add, "patient-weight": _patient_weight,
             "patients": _patients, "volume": _volume,
             "plan": _plan_command, "reserve": _reserve, "exposure": _exposure,
             "sets": _sets, "aliquots": _aliquots,
             "cmv-record": _cmv_record, "aliquot-issue": _aliquot_issue,
             "aliquot-transfuse": _aliquot_transfuse}

AREA = cli.DbArea("neonatal", register,
                  lambda args, store, out: _HANDLERS[args.neonatal_command](args, store, out))
