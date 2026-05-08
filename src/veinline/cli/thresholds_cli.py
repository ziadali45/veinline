"""Transfusion threshold commands: assess, record, summary.

``assess`` judges one decision without recording it (a read, no
``--actor`` needed); ``record`` stores the same decision under the
actor with its audit row, override justification included;
``summary`` reports one decision or the aggregate appropriateness
picture. All three print the full payload and exit 1 when a decision
in scope is inappropriate; borderline and justified overrides exit
0, and unusable input exits 2 as everywhere else.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import thresholds as th
from veinline.blood import ComponentType
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store
from veinline.thresholds_store import JudgedDecision, ThresholdStore, ThresholdSummary
from veinline.validation import parse_weight_grams


def _add_decision_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--patient", required=True,
                        help="opaque hospital patient reference, never a name")
    cli.add_component_type_argument(parser, required=True)
    parser.add_argument("--context", required=True,
                        help="indication/procedure, for example stable_restrictive, "
                             "acute_coronary_syndrome, major_surgery, obstetric_bleeding")
    parser.add_argument("--hb-g-l", type=int, default=None,
                        help="haemoglobin in g/L (red-cell decisions)")
    parser.add_argument("--platelet-count", type=int, default=None,
                        help="platelet count in x10^9/L (platelet decisions)")
    parser.add_argument("--inr", default=None, help="exact INR, e.g. 1.6 (plasma)")
    parser.add_argument("--fibrinogen", default=None,
                        help="exact fibrinogen in g/L, e.g. 1.4 (cryoprecipitate)")
    parser.add_argument("--weight-kg", default=None,
                        help="exact weight in kg; doses plasma at 15 mL/kg")
    parser.add_argument("--units", type=int, default=0,
                        help="units/doses/pools given; 0 withholds")
    parser.add_argument("--reassessed", action="store_true",
                        help="measurement/symptoms reassessed between units")
    parser.add_argument("--override-reason", default="none",
                        help="symptomatic, cardiac_ischaemia, patient_refusal, "
                             "pcc_unavailable, clinician_judgement, ...")
    parser.add_argument("--override-justification", default="",
                        help="why the threshold is departed from; captured verbatim")


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "thresholds", "transfusion threshold decision support")
    assess = commands.add_parser(
        "assess", help="judge one decision without recording it; exit 1 if inappropriate")
    _add_decision_arguments(assess)
    cli.add_at_argument(assess)
    record = commands.add_parser(
        "record", help="record one audited decision; exit 1 if inappropriate")
    record.add_argument("--id", required=True, help="unique decision identifier")
    _add_decision_arguments(record)
    cli.add_mutation_arguments(record)
    summary = commands.add_parser(
        "summary", help="one decision, or aggregate appropriateness; exit 1 if inappropriate")
    summary.add_argument("decision_id", nargs="?", default=None)
    cli.add_patient_argument(summary)
    cli.add_component_type_argument(summary)
    summary.add_argument("--classification", default=None,
                         help="appropriate, appropriate_with_override, borderline, "
                              "or inappropriate")
    cli.add_page_arguments(summary)


def _decision_from(args: argparse.Namespace, decision_id: str) -> th.ThresholdDecision:
    return th.ThresholdDecision(
        decision_id, args.patient, ComponentType.parse(args.component_type),
        th.ThresholdContext.parse(args.context), args.hb_g_l, args.platelet_count,
        cli.exact_fraction(args.inr, "inr") if args.inr else None,
        cli.exact_fraction(args.fibrinogen, "fibrinogen_g_l") if args.fibrinogen else None,
        parse_weight_grams(args.weight_kg, minimum=3_000, maximum=300_000,
                           outside="3..300kg") if args.weight_kg else None,
        args.units, args.reassessed, th.OverrideReason.parse(args.override_reason),
        args.override_justification, cli.at_moment(args), args.actor or "unrecorded",
        notes=getattr(args, "notes", ""))


def _judged_payload(judged: JudgedDecision) -> dict[str, object]:
    decision, assessment = judged.decision, judged.assessment
    return {
        "decision": render_values(
            decision,
            inr=cli.decimal_fraction_payload(decision.inr),
            fibrinogen_g_l=cli.decimal_fraction_payload(decision.fibrinogen_g_l)),
        "assessment": render_values(
            assessment,
            threshold=cli.decimal_fraction_payload(assessment.threshold),
            band_upper=cli.decimal_fraction_payload(assessment.band_upper),
            target=cli.decimal_fraction_payload(assessment.target),
            measurement=cli.decimal_fraction_payload(assessment.measurement),
            margin=cli.decimal_fraction_payload(assessment.margin)),
        "classification": assessment.classification.value,
        "standing": assessment.standing.value,
        "inappropriate": assessment.inappropriate,
        "unit_label": decision.policy.unit_label,
    }


def _judged_line(judged: JudgedDecision) -> str:
    decision, assessment = judged.decision, judged.assessment
    line = (f"{decision.decision_id}\t{decision.patient_ref}"
            f"\t{decision.component_type.value} {decision.context.value}"
            f"\t{decision.policy.measurement} {assessment.measurement} "
            f"{decision.policy.unit_label}"
            f"\t{decision.units_given} unit(s)\t{assessment.standing.value}"
            f"\t{assessment.classification.value}"
            f"\treassess {assessment.reassessment_lab} "
            f"{assessment.reassess_after_minutes}-{assessment.reassess_by_minutes} min")
    if decision.override_reason is not th.OverrideReason.NONE:
        line += f"\toverride {decision.override_reason.value}"
    return line


def _emit_judged(args: argparse.Namespace, judged: JudgedDecision, out: TextIO) -> int:
    """Full payload either way; exit 1 only when inappropriate."""
    cli.emit(args, _judged_payload(judged), _judged_line(judged), out)
    return 1 if judged.inappropriate else 0


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    del store  # a pure judgement; recording is the separate verb
    decision = th.validate_decision(_decision_from(args, "ASSESS"))
    return _emit_judged(args, JudgedDecision(decision, th.assess_decision(decision)), out)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    judged = ThresholdStore(store).record_decision(
        _decision_from(args, args.id), actor=args.actor)
    return _emit_judged(args, judged, out)


def _summary_payload(summary: ThresholdSummary) -> dict[str, object]:
    return {
        "total": summary.total, "appropriate": summary.appropriate,
        "appropriate_with_override": summary.appropriate_with_override,
        "borderline": summary.borderline, "inappropriate": summary.inappropriate,
        "overrides": summary.overrides,
        "inappropriate_rate": cli.decimal_fraction_payload(summary.inappropriate_rate),
        "multi_unit_decisions": summary.multi_unit_decisions,
        "single_unit_breaches": summary.single_unit_breaches,
        "single_unit_compliance_rate": cli.decimal_fraction_payload(
            summary.single_unit_compliance_rate),
        "by_component": [render_values(item) for item in summary.by_component],
        "decisions": [_judged_payload(item) for item in summary.decisions],
        "count": len(summary.decisions),
    }


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    thresholds = ThresholdStore(store)
    if args.decision_id:
        return _emit_judged(args, thresholds.get_decision(args.decision_id), out)
    summary = thresholds.summary(
        patient_ref=args.patient,
        component_type=cli.parse_or_none(ComponentType, args.component_type),
        classification=cli.parse_or_none(th.Appropriateness, args.classification),
        **cli.page_kwargs(args))
    text = (f"{summary.total} decision(s): {summary.appropriate} appropriate, "
            f"{summary.appropriate_with_override} with override, "
            f"{summary.borderline} borderline, {summary.inappropriate} inappropriate; "
            f"{summary.single_unit_breaches} single-unit breach(es)")
    lines = [text, *(_judged_line(item) for item in summary.decisions)]
    cli.emit(args, _summary_payload(summary), "\n".join(lines), out)
    return 1 if summary.inappropriate else 0


AREA = cli.DbArea("thresholds", register, cli.area_run(
    {"assess": _assess, "record": _record, "summary": _summary}, "thresholds_command"))
