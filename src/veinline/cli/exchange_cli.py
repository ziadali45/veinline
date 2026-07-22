"""Red-cell exchange commands: plan, session, summary.

``plan`` records the exact prescription -- Nadler blood volume,
fraction of patient cells remaining, donor units that must be
sickle-negative and phenotype matched, and the iron balance -- for
one sickle-cell patient. ``session`` records what was done and
answers exit 1 with the assessment payload when the measured
post-exchange HbS or haematocrit missed the plan's targets (the
session is still recorded and audited); ``summary`` does the same
for the patient's latest completed session. Unusable input exits 2,
as everywhere else.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import exchange as ex
from veinline.blood import BloodGroup
from veinline.cli import common as cli
from veinline.donors import Sex
from veinline.exchange_store import ExchangeStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date

_INDICATIONS = ("acute_chest, stroke, pre_operative, chronic_programme, "
                "priapism, multiorgan_failure, other")


def _id_argument(parser: argparse.ArgumentParser, noun: str) -> None:
    parser.add_argument("--id", required=True, help=f"unique {noun} identifier")


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "exchange", "red-cell exchange planning")
    plan = commands.add_parser("plan", help="plan one red-cell exchange")
    _id_argument(plan, "plan")
    cli.add_patient_argument(plan, required=True)
    plan.add_argument("--indication", required=True, help=_INDICATIONS)
    plan.add_argument("--sex", required=True, help="male or female (Nadler coefficients)")
    plan.add_argument("--height-cm", type=int, required=True)
    plan.add_argument("--weight-kg", required=True, help="exact weight, for example 70.5")
    plan.add_argument("--blood-group", required=True, help="for example O+")
    plan.add_argument("--initial-haematocrit", required=True, help="decimal, for example 0.25")
    plan.add_argument("--target-haematocrit", required=True, help="decimal, at most 0.33")
    plan.add_argument("--initial-hbs-percent", required=True, help="for example 85")
    plan.add_argument("--target-hbs-percent", default="30", help="default 30")
    plan.add_argument("--planned-on", required=True, help="session date, YYYY-MM-DD")
    plan.add_argument("--donor-unit-volume-ml", type=int, default=280)
    plan.add_argument("--donor-unit-haematocrit", default="0.60")
    plan.add_argument("--match-level", default="rh_kell", help="rh_kell or extended")
    plan.add_argument("--antibody-antigens", default=None,
                      help="comma-separated antigens units must lack, for example C,K")
    plan.add_argument("--max-unit-age-days", type=int, default=10)
    cli.add_mutation_arguments(plan)
    plans = commands.add_parser("plans", help="list exchange plans")
    cli.add_patient_argument(plans)
    cli.add_page_arguments(plans)
    session = commands.add_parser("session", help="record a performed exchange")
    _id_argument(session, "session")
    session.add_argument("--plan", required=True, help="exchange plan identifier")
    session.add_argument("--machine", required=True, help="apheresis machine identifier")
    session.add_argument("--units-used", type=int, required=True)
    session.add_argument("--processed-ml", type=int, required=True,
                         help="whole blood processed by the machine")
    session.add_argument("--post-haematocrit", default=None, help="measured, for example 0.29")
    session.add_argument("--post-hbs-percent", default=None, help="measured, for example 28")
    session.add_argument("--outcome", default="completed", help="completed or stopped")
    cli.add_mutation_arguments(session)
    sessions = commands.add_parser("sessions", help="list recorded exchanges")
    sessions.add_argument("--plan", default=None)
    cli.add_patient_argument(sessions)
    cli.add_page_arguments(sessions)
    summary = commands.add_parser("summary", help="one patient's exchange history")
    cli.add_patient_argument(summary, required=True)
    check = commands.add_parser("check-unit", help="judge an offered unit against a plan")
    check.add_argument("--plan", required=True, help="exchange plan identifier")
    check.add_argument("--unit", required=True, help="offered unit identifier")
    check.add_argument("--blood-group", required=True, help="unit group, for example O-")
    check.add_argument("--sickle-negative", action="store_true",
                       help="unit is labelled sickle-negative")
    check.add_argument("--leucodepleted", action="store_true",
                       help="unit is leucodepleted")
    check.add_argument("--negative-antigens", default=None,
                       help="comma-separated antigens typed negative on the unit")
    check.add_argument("--patient-negative-antigens", default=None,
                       help="antigens the patient lacks (default: every matched antigen)")
    check.add_argument("--age-days", type=int, required=True)
    check.add_argument("--volume-ml", type=int, default=280)
    check.add_argument("--haematocrit", default="0.60", help="unit haematocrit")


def _exact(value: Fraction) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _plan_payload(plan: ex.ExchangePlan) -> dict[str, object]:
    payload = render_values(plan)
    requirement = plan.requirement
    payload.update({
        "total_blood_volume_ml": _exact(plan.total_blood_volume_ml),
        "fraction_remaining": _exact(plan.fraction_remaining),
        "initial_rbc_ml": _exact(plan.initial_rbc_ml),
        "target_rbc_ml": _exact(plan.target_rbc_ml),
        "donor_rbc_ml": _exact(plan.donor_rbc_ml),
        "patient_rbc_removed_ml": _exact(plan.patient_rbc_removed_ml),
        "whole_blood_removed_ml": _exact(plan.whole_blood_removed_ml),
        "donor_volume_ml": _exact(plan.donor_volume_ml),
        "supplied_rbc_ml": _exact(plan.supplied_rbc_ml),
        "surplus_rbc_ml": _exact(plan.surplus_rbc_ml),
        "projected_hbs": _exact(plan.projected_hbs),
        "iron_removed_mg": _exact(plan.iron_removed_mg),
        "iron_infused_mg": _exact(plan.iron_infused_mg),
        "net_iron_mg": _exact(plan.net_iron_mg),
        "requirement": {
            "units": requirement.units, "sickle_negative": requirement.sickle_negative,
            "leucodepleted": requirement.leucodepleted,
            "match_level": requirement.match_level.value,
            "phenotype_match_antigens": list(requirement.phenotype_match_antigens),
            "antibody_negative_antigens": list(requirement.antibody_negative_antigens),
            "max_unit_age_days": requirement.max_unit_age_days,
        },
    })
    return payload


def _plan_line(plan: ex.ExchangePlan) -> str:
    return (f"{plan.plan_id}\t{plan.patient_ref}\t{plan.indication.value}"
            f"\t{plan.planned_on.isoformat()}\tFCR {plan.fraction_remaining}"
            f"\t{plan.units_required} units sickle-negative {plan.match_level.value}"
            f"\tHbS {plan.initial_hbs}->{plan.projected_hbs}"
            f"\tnet iron {plan.net_iron_mg}mg")


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    plan = ex.build_plan(
        args.id, args.patient, indication=ex.ExchangeIndication.parse(args.indication),
        sex=Sex.parse(args.sex), height_cm=args.height_cm,
        weight_grams=ex.parse_exchange_weight_kg(args.weight_kg),
        blood_group=BloodGroup.parse(args.blood_group),
        initial_haematocrit=ex.parse_haematocrit(args.initial_haematocrit,
                                                 "initial_haematocrit"),
        target_haematocrit=ex.parse_haematocrit(args.target_haematocrit, "target_haematocrit"),
        initial_hbs=ex.parse_hbs_percent(args.initial_hbs_percent, "initial_hbs"),
        target_hbs=ex.parse_hbs_percent(args.target_hbs_percent, "target_hbs"),
        planned_on=parse_date(args.planned_on, "planned_on"),
        # The store stamps the audited actor and refuses a blank one
        # with blank_actor; the placeholder never reaches the database.
        created_at=cli.at_moment(args), created_by=args.actor.strip() or "unattributed",
        donor_unit_volume_ml=args.donor_unit_volume_ml,
        donor_unit_haematocrit=ex.parse_haematocrit(args.donor_unit_haematocrit,
                                                    "donor_unit_haematocrit"),
        match_level=ex.MatchLevel.parse(args.match_level),
        antibody_antigens=ex.parse_antigen_list(args.antibody_antigens),
        max_unit_age_days=args.max_unit_age_days, notes=args.notes)
    stored = ExchangeStore(store).add_plan(plan, actor=args.actor)
    cli.log.info("exchange.plan_recorded", plan_id=stored.plan_id, actor=args.actor)
    return cli.emit(args, {"plan": _plan_payload(stored)}, _plan_line(stored), out)


def _plans(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = ExchangeStore(store).list_plans(patient_ref=args.patient,
                                            limit=args.limit, offset=args.offset)
    return cli.emit_listing(args, "plans", [_plan_payload(plan) for plan in found],
                            [_plan_line(plan) for plan in found], "no plans found", out=out)


def _session_line(session: ex.ExchangeSession, assessment: ex.SessionAssessment) -> str:
    verdict = ex.verdict_text(assessment.target_met, assessment.reason_codes)
    return (f"{session.session_id}\t{session.plan_id}\t{session.performed_at.isoformat()}"
            f"\t{session.units_used} units\t{session.processed_ml}ml processed"
            f"\t{session.outcome.value}\t{verdict}")


def _session(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    session = ex.ExchangeSession(
        args.id, args.plan, "", args.machine, cli.at_moment(args), args.units_used,
        args.processed_ml,
        ex.parse_haematocrit(args.post_haematocrit, "post_haematocrit")
        if args.post_haematocrit else None,
        ex.parse_hbs_percent(args.post_hbs_percent, "post_hbs")
        if args.post_hbs_percent else None,
        ex.ExchangeOutcome.parse(args.outcome), recorded_by=args.actor,
        notes=args.notes)
    recorded, assessment = ExchangeStore(store).record_session(session, actor=args.actor)
    cli.log.info("exchange.session_recorded", session_id=recorded.session_id,
                 target_met=assessment.target_met, actor=args.actor)
    payload: dict[str, object] = {"session": render_values(recorded),
                                  "assessment": render_values(assessment)}
    return cli.emit_verdict(args, payload, _session_line(recorded, assessment), out,
                            ok=assessment.target_met)


def _sessions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    exchange = ExchangeStore(store)
    found = exchange.list_sessions(plan_id=args.plan, patient_ref=args.patient,
                                   limit=args.limit, offset=args.offset)
    assessed = [(item, ex.assess_session(exchange.get_plan(item.plan_id), item))
                for item in found]
    session_entries: list[dict[str, object]] = [
        {"session": render_values(item), "assessment": render_values(verdict)}
        for item, verdict in assessed]
    return cli.emit_listing(args, "sessions", session_entries,
                            [_session_line(item, verdict) for item, verdict in assessed],
                            "no sessions found", out=out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = ExchangeStore(store).summary(args.patient)
    summary_payload: dict[str, object] = {
        "patient_ref": summary.patient_ref, "plans": summary.plans,
        "sessions": summary.sessions, "completed_sessions": summary.completed_sessions,
        "stopped_sessions": summary.stopped_sessions, "units_used": summary.units_used,
        "donor_rbc_supplied_ml": _exact(summary.donor_rbc_supplied_ml),
        "planned_net_iron_mg": _exact(summary.planned_net_iron_mg),
        "gross_iron_infused_mg": _exact(summary.gross_iron_infused_mg),
        "target_met_sessions": summary.target_met_sessions,
        "latest_post_hbs": cli.fraction_payload(summary.latest_post_hbs, decimal=True),
        "latest_target_met": summary.latest_target_met,
        "reason_codes": list(summary.reason_codes),
    }
    verdict = ex.verdict_text(bool(summary.latest_target_met), summary.reason_codes)
    text = (f"{summary.patient_ref}\t{summary.plans} plans\t{summary.sessions} sessions"
            f"\t{summary.units_used} units\tgross iron {summary.gross_iron_infused_mg}mg"
            f"\t{verdict}")
    cli.emit(args, summary_payload, text, out)
    return 0 if summary.latest_target_met else 1


def _check_unit(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    plan = ExchangeStore(store).get_plan(args.plan)
    candidate = ex.CandidateUnit(
        args.unit, BloodGroup.parse(args.blood_group), args.sickle_negative,
        args.leucodepleted, ex.parse_antigen_list(args.negative_antigens),
        args.age_days, args.volume_ml,
        ex.parse_haematocrit(args.haematocrit, "unit_haematocrit"))
    patient_negative = (ex.parse_antigen_list(args.patient_negative_antigens)
                        if args.patient_negative_antigens else None)
    verdict = ex.check_candidate_unit(plan, candidate, patient_negative)
    unit_payload: dict[str, object] = {
        "unit_id": verdict.unit_id, "plan_id": verdict.plan_id,
        "suitable": verdict.suitable, "reason_codes": list(verdict.reason_codes),
        "required_negative_antigens": list(verdict.required_negative_antigens),
        "missing_antigens": list(verdict.missing_antigens),
        "rbc_ml": _exact(verdict.rbc_ml),
    }
    text = (f"{verdict.unit_id}\t{verdict.plan_id}\t"
            + ("suitable" if verdict.suitable
               else "not suitable: " + ", ".join(verdict.reason_codes)))
    cli.emit(args, unit_payload, text, out)
    return 0 if verdict.suitable else 1


_HANDLERS = {"plan": _plan, "plans": _plans, "session": _session,
             "sessions": _sessions, "summary": _summary, "check-unit": _check_unit}

AREA = cli.DbArea("exchange", register, cli.area_run(_HANDLERS, "exchange_command"))
