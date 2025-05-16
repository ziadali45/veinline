"""Massive transfusion protocol commands.

Exit 1 carries the payload when activation criteria are met, a lab
panel misses its targets, or cumulative ratios are noncompliant, so
scripts can branch on the code and still read why; unusable input
exits 2 as everywhere else. ``assess`` is a read (area-scoped in
``roles`` because competency ``assess`` mutates); ``summary`` is a
global read verb. Activate/pack/deactivate mutate and need an actor.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import mtp
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.mtp_store import MtpStore, MtpSummary
from veinline.records import render_values
from veinline.store import Store


def _add_vitals(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--mechanism", required=True,
                        help="penetrating, blunt, or other")
    parser.add_argument("--sbp", type=int, required=True, help="systolic BP, mmHg")
    parser.add_argument("--hr", type=int, required=True, help="heart rate, /min")
    parser.add_argument("--fast-positive", action="store_true",
                        help="FAST examination positive")


def _add_lab_arguments(parser: argparse.ArgumentParser) -> None:
    """Optional intra-protocol panel; supplied whole or not at all."""
    parser.add_argument("--hb", type=int, default=None, help="haemoglobin, g/L")
    parser.add_argument("--platelets", type=int, default=None,
                        help="platelets, x10^9/L")
    parser.add_argument("--fibrinogen", default=None, help="fibrinogen, g/L")
    parser.add_argument("--inr", default=None, help="INR")
    parser.add_argument("--ionised-calcium", default=None,
                        help="ionised calcium, mmol/L")


def _lab_panel(args: argparse.Namespace) -> mtp.LabPanel | None:
    supplied = [args.hb, args.platelets, args.fibrinogen, args.inr, args.ionised_calcium]
    if all(value is None for value in supplied):
        return None
    if any(value is None for value in supplied):
        reject("a lab panel needs --hb, --platelets, --fibrinogen, --inr, and "
               "--ionised-calcium together", "incomplete_lab_panel")
    return mtp.validate_lab_panel(mtp.LabPanel(
        args.hb, args.platelets, mtp.parse_exact(args.fibrinogen, "fibrinogen_g_l"),
        mtp.parse_exact(args.inr, "inr"),
        mtp.parse_exact(args.ionised_calcium, "ionised_calcium_mmol_l")))


def _assessment(args: argparse.Namespace) -> mtp.ActivationAssessment:
    return mtp.ActivationAssessment(args.patient, mtp.Mechanism.parse(args.mechanism),
                                    args.sbp, args.hr, args.fast_positive)


def _labs_payload(panel: mtp.LabPanel | None) -> dict[str, object] | None:
    if panel is None:
        return None
    verdict = mtp.evaluate_labs(panel)
    return {"haemoglobin_g_l": panel.haemoglobin_g_l,
            "platelets_10e9_l": panel.platelets_10e9_l,
            "fibrinogen_g_l": cli.fraction_payload(panel.fibrinogen_g_l, decimal=True),
            "inr": cli.fraction_payload(panel.inr, decimal=True),
            "ionised_calcium_mmol_l": cli.fraction_payload(
                panel.ionised_calcium_mmol_l, decimal=True),
            "compliant": verdict.compliant,
            "findings": [render_values(finding) for finding in verdict.findings]}


def _verdict_payload(assessment: mtp.ActivationAssessment,
                     verdict: mtp.ActivationVerdict) -> dict[str, object]:
    return {"patient_ref": assessment.patient_ref,
            "mechanism": assessment.mechanism.value,
            "systolic_bp": assessment.systolic_bp, "heart_rate": assessment.heart_rate,
            "fast_positive": assessment.fast_positive, "abc_score": verdict.abc_score,
            "abc_criteria": list(verdict.abc_criteria),
            "shock_index": cli.fraction_payload(verdict.shock_index, decimal=True),
            "criteria_met": verdict.criteria_met, "reasons": list(verdict.reasons)}


def _activation_payload(activation: mtp.Activation) -> dict[str, object]:
    payload = render_values(activation)
    payload["shock_index"] = cli.fraction_payload(activation.shock_index, decimal=True)
    return payload


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("mtp", help="massive transfusion protocol")
    commands = parser.add_subparsers(dest="mtp_command", required=True)
    assess = commands.add_parser("assess", help="judge activation criteria and labs")
    assess.add_argument("--patient", required=True, help="opaque patient reference")
    _add_vitals(assess)
    _add_lab_arguments(assess)
    activate = commands.add_parser("activate", help="activate the protocol")
    activate.add_argument("--id", required=True, help="unique activation identifier")
    activate.add_argument("--patient", required=True, help="opaque patient reference")
    _add_vitals(activate)
    activate.add_argument("--override-reason", default="",
                          help="required when criteria are not met")
    cli.add_mutation_arguments(activate)
    _register_pack_commands(commands)


def _register_pack_commands(commands: cli.SubParsers) -> None:
    pack = commands.add_parser("pack", help="issue the next protocol pack")
    pack.add_argument("activation_id")
    pack.add_argument("--id", default=None, help="pack identifier (default derived)")
    for flag, help_text in (("--rbc", "red-cell units issued (default 6)"),
                            ("--plasma", "plasma units issued (default 6)"),
                            ("--platelet-doses", "platelet doses issued (default 1)")):
        pack.add_argument(flag, type=int, default=None, help=help_text)
    for component in ("rbc", "plasma", "platelet-doses"):
        pack.add_argument(f"--{component}-transfused", type=int, default=None)
        pack.add_argument(f"--{component}-returned", type=int, default=0)
        pack.add_argument(f"--{component}-wasted", type=int, default=0)
    cli.add_mutation_arguments(pack)
    deactivate = commands.add_parser("deactivate", help="stand the protocol down")
    deactivate.add_argument("activation_id")
    deactivate.add_argument("--sbp", type=int, required=True, help="systolic BP, mmHg")
    deactivate.add_argument("--hr", type=int, required=True, help="heart rate, /min")
    deactivate.add_argument("--bleeding-controlled", action="store_true")
    _add_lab_arguments(deactivate)
    deactivate.add_argument("--override-reason", default="",
                            help="required when recovery criteria are not met")
    cli.add_at_argument(deactivate)
    summary = commands.add_parser("summary", help="packs, ratios, wastage, next pack")
    summary.add_argument("activation_id")


def _assess(args: argparse.Namespace, _store: Store, out: TextIO) -> int:
    assessment = _assessment(args)
    verdict = mtp.assess_activation(assessment)
    panel = _lab_panel(args)
    labs = _labs_payload(panel)
    payload = _verdict_payload(assessment, verdict)
    payload["labs"] = labs
    text = (f"{assessment.patient_ref}\tABC {verdict.abc_score}/4"
            f"\tshock index {verdict.shock_index}"
            f"\t{'criteria met' if verdict.criteria_met else 'criteria not met'}")
    if verdict.reasons:
        text += f": {', '.join(verdict.reasons)}"
    if panel is not None:
        missed = mtp.evaluate_labs(panel).findings
        if missed:
            text += "\tlabs: " + ", ".join(finding.code for finding in missed)
    cli.emit(args, payload, text, out)
    lab_miss = labs is not None and not labs["compliant"]
    return 1 if verdict.criteria_met or lab_miss else 0


def _activate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    activation = MtpStore(store).activate(
        _assessment(args), activation_id=args.id, actor=args.actor,
        at=cli.at_moment(args), override_reason=args.override_reason, notes=args.notes)
    payload: dict[str, object] = {"activation": _activation_payload(activation),
                                  "first_pack": _pack_plan_payload(mtp.plan_pack(1))}
    text = (f"{activation.activation_id}\t{activation.patient_ref}\tactive"
            f"\tABC {activation.abc_score}/4\tshock index {activation.shock_index}")
    cli.emit(args, payload, text, out)
    return 0


def _pack_plan_payload(plan: mtp.PackPlan) -> dict[str, object]:
    payload = render_values(plan)
    payload["platelet_equivalents"] = plan.platelet_equivalents
    payload["cumulative_platelet_equivalents"] = plan.cumulative_platelet_equivalents
    return payload


def _totals_payload(summary: MtpSummary) -> dict[str, object]:
    totals = summary.totals
    return {"pack_count": totals.pack_count,
            "red_cells": render_values(totals.red_cells),
            "plasma": render_values(totals.plasma),
            "platelet_doses": render_values(totals.platelet_doses),
            "platelet_equivalents_transfused": totals.platelet_equivalents_transfused,
            "plasma_ratio": cli.fraction_payload(totals.plasma_ratio, decimal=True),
            "platelet_ratio": cli.fraction_payload(totals.platelet_ratio, decimal=True),
            "ratio_compliant": totals.ratio_compliant,
            "wastage_rate": cli.fraction_payload(totals.wastage_rate, decimal=True),
            "return_rate": cli.fraction_payload(totals.return_rate, decimal=True),
            "unaccounted": totals.unaccounted,
            "calcium_doses_due": totals.calcium_doses_due,
            "fibrinogen_assessments_due": totals.fibrinogen_assessments_due}


def _summary_payload(summary: MtpSummary) -> dict[str, object]:
    return {"activation": _activation_payload(summary.activation),
            "packs": [render_values(pack) for pack in summary.packs],
            "totals": _totals_payload(summary),
            "next_pack": (_pack_plan_payload(summary.next_pack)
                          if summary.next_pack is not None else None)}


def _summary_line(summary: MtpSummary) -> str:
    totals = summary.totals
    line = (f"{summary.activation.activation_id}\t{summary.activation.patient_ref}"
            f"\t{summary.activation.status.value}\t{totals.pack_count} packs"
            f"\ttransfused {totals.red_cells.transfused}R/{totals.plasma.transfused}P/"
            f"{totals.platelet_doses.transfused}Plt"
            f"\tplasma ratio {totals.plasma_ratio}"
            f"\tplatelet ratio {totals.platelet_ratio}"
            f"\t{'ratio compliant' if totals.ratio_compliant else 'ratio NONCOMPLIANT'}"
            f"\twastage {totals.wastage_rate}\treturns {totals.return_rate}")
    if summary.next_pack is not None:
        line += f"\tnext pack {summary.next_pack.pack_number}"
    return line


def _pack(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    mtp_store = MtpStore(store)
    pack = mtp_store.issue_pack(
        args.activation_id, actor=args.actor, pack_id=args.id, at=cli.at_moment(args),
        rbc_issued=mtp.PACK_RED_CELLS if args.rbc is None else args.rbc,
        plasma_issued=mtp.PACK_PLASMA if args.plasma is None else args.plasma,
        platelet_doses_issued=(mtp.PACK_PLATELET_DOSES if args.platelet_doses is None
                               else args.platelet_doses),
        rbc_transfused=args.rbc_transfused, plasma_transfused=args.plasma_transfused,
        platelet_doses_transfused=args.platelet_doses_transfused,
        rbc_returned=args.rbc_returned, plasma_returned=args.plasma_returned,
        platelet_doses_returned=args.platelet_doses_returned, rbc_wasted=args.rbc_wasted,
        plasma_wasted=args.plasma_wasted,
        platelet_doses_wasted=args.platelet_doses_wasted, notes=args.notes)
    summary = mtp_store.summary(args.activation_id)
    payload = _summary_payload(summary)
    payload["pack"] = render_values(pack)
    cli.emit(args, payload, _summary_line(summary), out)
    return 0 if summary.totals.ratio_compliant else 1


def _deactivate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    panel = _lab_panel(args)
    verdict = mtp.assess_deactivation(bleeding_controlled=args.bleeding_controlled,
                                      systolic_bp=args.sbp, heart_rate=args.hr, labs=panel)
    activation = MtpStore(store).deactivate(
        args.activation_id, actor=args.actor, bleeding_controlled=args.bleeding_controlled,
        systolic_bp=args.sbp, heart_rate=args.hr, labs=panel, at=cli.at_moment(args),
        override_reason=args.override_reason)
    payload: dict[str, object] = {
        "activation": _activation_payload(activation), "ready": verdict.ready,
        "shock_index": cli.fraction_payload(verdict.shock_index, decimal=True),
        "unmet": list(verdict.unmet), "labs": _labs_payload(panel)}
    text = (f"{activation.activation_id}\t{activation.patient_ref}\tdeactivated"
            f"\t{activation.deactivation_reason}")
    cli.emit(args, payload, text, out)
    return 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = MtpStore(store).summary(args.activation_id)
    cli.emit(args, _summary_payload(summary), _summary_line(summary), out)
    return 0 if summary.totals.ratio_compliant else 1


AREA = cli.DbArea("mtp", register, cli.area_run(
    {"assess": _assess, "activate": _activate, "pack": _pack,
     "deactivate": _deactivate, "summary": _summary}, "mtp_command"))
