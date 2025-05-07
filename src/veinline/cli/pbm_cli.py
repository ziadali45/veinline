"""Patient blood management commands.

Exit 1 carries the payload whenever the answer is anaemic, below
target, or bundle-non-compliant, so scripts can branch on the code
and still read why; unusable input exits 2 as everywhere else.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import pbm
from veinline.cli import common as cli
from veinline.donors import Sex
from veinline.ferritin import parse_ferritin
from veinline.pbm_store import PatientPbmSummary, PbmStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now
from veinline.validation import parse_weight_grams


def _screening_payload(screening: pbm.PreopScreening) -> dict[str, object]:
    payload = render_values(screening)
    payload["haemoglobin_g_dl"] = cli.fraction_payload(screening.haemoglobin_g_dl, decimal=True)
    payload["ferritin_ng_ml"] = cli.fraction_payload(screening.ferritin_ng_ml, decimal=True)
    payload["severity"] = screening.severity.value
    payload["anaemic"] = screening.anaemic
    payload["target_hb_g_dl"] = cli.fraction_payload(screening.target_hb_g_dl, decimal=True)
    payload["meets_target"] = screening.meets_target
    payload["iron_deficient"] = screening.iron_deficient
    payload["days_to_surgery"] = screening.days_to_surgery
    return payload


def _screening_line(screening: pbm.PreopScreening) -> str:
    line = (f"{screening.screening_id}\t{screening.patient_ref}\t{screening.procedure.value}"
            f"\tHb {screening.haemoglobin_g_dl} g/dL\t{screening.severity.value}"
            f"\ttarget {screening.target_hb_g_dl} g/dL")
    if not screening.meets_target:
        line += "\tbelow target"
    return line


def _bundle_payload(bundle: pbm.BundleCompliance) -> dict[str, object]:
    return {"screening_id": bundle.screening_id, "compliant": bundle.compliant,
            "score": cli.fraction_payload(bundle.score, decimal=True),
            "satisfied_count": bundle.satisfied_count,
            "applicable_count": bundle.applicable_count, "missed": list(bundle.missed),
            "elements": [render_values(element) for element in bundle.elements]}


def _bundle_line(bundle: pbm.BundleCompliance) -> str:
    line = (f"{bundle.screening_id}\tbundle {bundle.satisfied_count}/"
            f"{bundle.applicable_count} ({bundle.score})")
    if bundle.missed:
        line += f"\tmissed: {', '.join(bundle.missed)}"
    return line


def _summary_payload(summary: PatientPbmSummary) -> dict[str, object]:
    return {"patient_ref": summary.patient_ref, "anaemic": summary.anaemic,
            "compliant": summary.compliant, "screening_count": len(summary.screenings),
            "latest_screening": _screening_payload(summary.latest),
            "plan": render_values(summary.plan) if summary.plan else None,
            "salvage": [render_values(record) for record in summary.salvage],
            "episodes": [render_values(episode) for episode in summary.episodes],
            "bundle": _bundle_payload(summary.bundle)}


def _summary_line(summary: PatientPbmSummary) -> str:
    return (f"{summary.patient_ref}\t{_screening_line(summary.latest)}"
            f"\t{_bundle_line(summary.bundle)}")


def register(sub: cli.SubParsers) -> None:
    area = sub.add_parser("pbm", help="patient blood management")
    commands = area.add_subparsers(dest="pbm_command", required=True)
    screen = commands.add_parser("screen", help="record a pre-operative anaemia screening")
    screen.add_argument("--id", required=True, help="unique screening identifier")
    screen.add_argument("--patient", required=True, help="opaque hospital patient reference")
    screen.add_argument("--sex", required=True, help="female, male, or unspecified")
    screen.add_argument("--procedure", required=True,
                        help="minor, major_orthopaedic, cardiac, major_abdominal,"
                             " vascular, or obstetric")
    screen.add_argument("--hb", required=True, help="exact haemoglobin in g/dL, e.g. 11.5")
    screen.add_argument("--ferritin", default=None, help="exact ferritin in ng/mL")
    screen.add_argument("--screened-on", default=None, help="screening date, YYYY-MM-DD")
    screen.add_argument("--surgery-on", default=None, help="planned surgery date, YYYY-MM-DD")
    screen.add_argument("--weight-kg", default=None, help="exact weight, for example 70.5")
    cli.add_notes_argument(screen)
    _register_plan(commands)
    _register_rest(commands)


def _register_plan(commands: cli.SubParsers) -> None:
    plan = commands.add_parser("plan", help="record the PBM bundle plan for a screening")
    plan.add_argument("--id", required=True, help="unique plan identifier")
    plan.add_argument("--screening", required=True, help="screening identifier")
    plan.add_argument("--planned-on", default=None, help="plan date, YYYY-MM-DD")
    plan.add_argument("--iron-action", default=None,
                      help="none, oral, intravenous, referral, or measure_ferritin"
                           " (default: the recommendation)")
    plan.add_argument("--iron-preparation", default=None)
    plan.add_argument("--iron-dose-mg", type=int, default=None)
    plan.add_argument("--iron-doses-per-week", type=int, default=None)
    plan.add_argument("--iron-duration-days", type=int, default=None)
    plan.add_argument("--oral-intolerant", action="store_true",
                      help="oral iron not tolerated; steers the recommendation")
    plan.add_argument("--txa-decision", default=None, help="give, withhold, or not_indicated")
    plan.add_argument("--txa-dose-mg", type=int, default=None)
    plan.add_argument("--contraindication", action="append", default=None,
                      dest="contraindications", help="tranexamic acid contraindication")
    plan.add_argument("--salvage-planned", action=argparse.BooleanOptionalAction, default=None)
    cli.add_notes_argument(plan)


def _register_rest(commands: cli.SubParsers) -> None:
    """Salvage, episode, and report commands; filled in below."""


def _screen(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    screened_on = parse_date_or_none(args.screened_on, "screened-on") or utc_now().date()
    screening = pbm.PreopScreening(
        args.id, args.patient, Sex.parse(args.sex), pbm.ProcedureCategory.parse(args.procedure),
        pbm.parse_hb(args.hb), screened_on, args.actor,
        ferritin_ng_ml=parse_ferritin(args.ferritin) if args.ferritin else None,
        surgery_on=parse_date_or_none(args.surgery_on, "surgery-on"),
        weight_grams=(parse_weight_grams(args.weight_kg, minimum=30_000, maximum=300_000,
                                         outside="30..300kg") if args.weight_kg else None),
        notes=args.notes)
    stored = PbmStore(store).record_screening(screening, actor=args.actor)
    payload: dict[str, object] = {"screening": _screening_payload(stored),
               "iron_recommendation": render_values(pbm.recommend_iron(stored)),
               "txa_assessment": render_values(pbm.assess_txa(stored))}
    cli.emit(args, payload, _screening_line(stored), out)
    return 1 if stored.anaemic or not stored.meets_target else 0


def _iron_defaults(action: pbm.IronAction,
                   recommendation: pbm.IronTherapyRecommendation) -> tuple[str, int, int, int]:
    """Preparation/dose/frequency/duration when the plan omits them."""
    if action is recommendation.action:
        return (recommendation.preparation, recommendation.dose_mg,
                recommendation.doses_per_week, recommendation.duration_days)
    return {pbm.IronAction.ORAL: ("ferrous_sulfate", 65, 3, 42),
            pbm.IronAction.INTRAVENOUS: ("ferric_carboxymaltose", 1000, 0, 1)}.get(
                action, ("none", 0, 0, 0))


def _plan(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pbm_store = PbmStore(store)
    screening = pbm_store.get_screening(args.screening)
    recommendation = pbm.recommend_iron(screening, oral_intolerant=args.oral_intolerant)
    action = (pbm.IronAction.parse(args.iron_action) if args.iron_action
              else recommendation.action)
    preparation, dose, per_week, duration = _iron_defaults(action, recommendation)
    contraindications = tuple(args.contraindications or ())
    assessment = pbm.assess_txa(screening, contraindications)
    decision = (pbm.TxaDecision.parse(args.txa_decision) if args.txa_decision
                else assessment.decision)
    planned_on = parse_date_or_none(args.planned_on, "planned-on") or utc_now().date()
    plan = pbm.PbmPlan(
        args.id, screening.screening_id, planned_on, action,
        args.iron_preparation or preparation,
        args.iron_dose_mg if args.iron_dose_mg is not None else dose,
        args.iron_doses_per_week if args.iron_doses_per_week is not None else per_week,
        args.iron_duration_days if args.iron_duration_days is not None else duration,
        decision,
        args.txa_dose_mg if args.txa_dose_mg is not None
        else assessment.dose_mg if decision is pbm.TxaDecision.GIVE else 0,
        contraindications,
        screening.procedure.salvage_eligible if args.salvage_planned is None
        else args.salvage_planned,
        args.actor, notes=args.notes)
    stored = pbm_store.record_plan(plan, actor=args.actor)
    payload: dict[str, object] = {"plan": render_values(stored),
               "iron_recommendation": render_values(recommendation),
               "txa_assessment": render_values(assessment)}
    text = (f"{stored.plan_id}\t{stored.screening_id}\tiron {stored.iron_action.value}"
            f" {stored.iron_dose_mg}mg\tTXA {stored.txa_decision.value}"
            f" {stored.txa_dose_mg}mg\tsalvage planned {stored.salvage_planned}")
    cli.emit(args, payload, text, out)
    return 0


AREA = cli.DbArea("pbm", register, cli.area_run(
    {"screen": _screen, "plan": _plan}, "pbm_command"))
