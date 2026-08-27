"""Discrepancy commands: open, step, analyse, resolve, overdue.

``open`` records every forward and reverse grade, ``step`` records one
ordered resolution step, and ``analyse`` answers the classification,
ranked causes, next steps, safe component selection and SLA standing
(exit 1 while no group is proven).  ``resolve`` signs off only the
group the live analysis proves; ``overdue`` lists unresolved cases
past their priority clock (exit 1 while any stands).  Bad input
exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import discrepancy as dc
from veinline.blood import BloodGroup
from veinline.cli import common as cli
from veinline.discrepancy_store import DiscrepancyStore
from veinline.records import render_values
from veinline.store import Store

_GRADES = ("anti-a", "anti-b", "anti-d", "anti-a1", "anti-ab",
           "a1-cells", "b-cells", "o-cells")
_FLAGS = ("recent-transfusion", "hsct", "hypogammaglobulinaemia",
          "paraproteinaemia", "sepsis-or-malignancy")


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "discrepancy", "ABO/Rh discrepancy resolution")
    open_case = commands.add_parser("open", help="open a discrepancy case")
    open_case.add_argument("case_id")
    cli.add_patient_ref_argument(open_case)
    open_case.add_argument("--sample", required=True, help="sample identifier")
    open_case.add_argument("--age", type=int, required=True, help="patient age in years")
    for flag in _GRADES:
        open_case.add_argument(f"--{flag}", type=int, required=True,
                               help=f"{flag} reaction grade 0..4")
    open_case.add_argument("--autocontrol", type=int, default=0,
                           help="autocontrol reaction grade 0..4")
    open_case.add_argument("--mixed-field", default="",
                           help="reactions showing mixed field, comma-separated: "
                                + ", ".join(dc.REACTIONS))
    open_case.add_argument("--historical-group", default=None,
                           help="historical blood group, e.g. A+")
    open_case.add_argument("--priority", default="routine", help="urgent or routine")
    for flag in _FLAGS:
        open_case.add_argument(f"--{flag}", action="store_true",
                               help=f"context: {flag.replace('-', ' ')}")
    cli.add_mutation_arguments(open_case)
    step = commands.add_parser("step", help="record one resolution step")
    step.add_argument("case_id")
    step.add_argument("step_id")
    step.add_argument("kind", help=", ".join(kind.value for kind in dc.StepKind))
    step.add_argument("--finding", required=True,
                      help=", ".join(finding.value for finding in dc.Finding))
    step.add_argument("--suggested-group", default=None,
                      help="group this step proves, e.g. A+")
    cli.add_mutation_arguments(step)
    analyse = commands.add_parser(
        "analyse", help="classification and verdict; exit 1 unresolved")
    analyse.add_argument("case_id")
    cli.add_datetime_argument(analyse, "--as-of")
    resolve = commands.add_parser("resolve", help="sign off the proven group")
    resolve.add_argument("case_id")
    resolve.add_argument("--group", required=True, help="proven blood group, e.g. A+")
    cli.add_mutation_arguments(resolve)
    for verb, help_text in (("begin", "start investigating an open case"),
                            ("close", "close a resolved case"),
                            ("cancel", "cancel an unresolved case")):
        command = commands.add_parser(verb, help=help_text)
        command.add_argument("case_id")
        cli.add_mutation_arguments(command)
    listing = commands.add_parser("list", help="list discrepancy cases")
    listing.add_argument("--patient", default=None, help="patient reference")
    listing.add_argument("--status", default=None, help="case status filter")
    cli.add_page_arguments(listing)  # --limit/--offset
    overdue = commands.add_parser(
        "overdue", help="unresolved cases past SLA; exit 1 if any")
    cli.add_datetime_argument(overdue, "--as-of")


def _case_line(case: dc.DiscrepancyCase) -> str:
    assigned = case.assigned_group.value if case.assigned_group else "-"
    return (f"{case.case_id}\t{case.patient_ref}\tsample {case.sample_id}"
            f"\t{case.status.value}\tassigned {assigned}")


def _analysis_payload(case: dc.DiscrepancyCase, analysis: dc.Analysis,
                      sla: dc.SlaAssessment) -> dict[str, object]:
    return {"case": render_values(case),
        "forward_abo": analysis.forward_abo.value,
        "reverse_abo": analysis.reverse_abo.value,
        "candidate_abo": analysis.candidate_abo.value,
        "patterns": [pattern.value for pattern in analysis.patterns],
        "anomalies": list(analysis.anomalies),
        "causes": [{"cause": cause.cause.value, "score": cause.score,
                    "reason_codes": list(cause.reason_codes)}
                   for cause in analysis.causes],
        "recommended_steps": [step.value for step in analysis.recommended_steps],
        "assigned_group": (analysis.assigned_group.value
                           if analysis.assigned_group else None),
        "assignment_basis": analysis.assignment_basis,
        "components": {"red_cell_group": analysis.components.red_cell_group,
                       "plasma_group": analysis.components.plasma_group,
                       "platelet_group": analysis.components.platelet_group,
                       "basis": analysis.components.basis},
        "sla": {"due_at": sla.due_at.isoformat(), "state": sla.state,
                "remaining_minutes": sla.remaining_minutes,
                "breached": sla.breached},
        "reason_codes": list(analysis.reason_codes),
    }


def _open_case(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    grades = {flag.replace("-", "_"): getattr(args, flag.replace("-", "_"))
              for flag in _GRADES}
    case = dc.DiscrepancyCase(
        case_id=args.case_id, patient_ref=args.ref, sample_id=args.sample, opened_at=at,
        age_years=args.age, autocontrol=args.autocontrol,
        priority=dc.Priority.parse(args.priority),
        historical_group=(BloodGroup.parse(args.historical_group)
                          if args.historical_group else None),
        mixed_field=tuple(part.strip() for part in args.mixed_field.split(",")
                          if part.strip()),
        actor=args.actor, notes=args.notes, **grades,
        **{flag.replace("-", "_"): getattr(args, flag.replace("-", "_"))
           for flag in _FLAGS})
    stored = DiscrepancyStore(store).open_case(case, at=at, actor=args.actor)
    analysis = dc.analyse(stored)
    payload = _analysis_payload(stored, analysis, dc.sla(stored, now=at))
    text = (f"{_case_line(stored)}\tforward {analysis.forward_abo.value}"
            f"\treverse {analysis.reverse_abo.value}"
            f"\t{','.join(p.value for p in analysis.patterns)}")
    return cli.emit(args, payload, text, out)


def _step(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    step = dc.ResolutionStep(
        step_id=args.step_id, case_id=args.case_id, kind=dc.StepKind.parse(args.kind),
        finding=dc.Finding.parse(args.finding), performed_at=cli.at_moment(args),
        suggested_group=(BloodGroup.parse(args.suggested_group)
                         if args.suggested_group else None),
        actor=args.actor, notes=args.notes)
    stored = DiscrepancyStore(store).record_step(
        step, at=cli.at_moment(args), actor=args.actor)
    text = (f"{stored.case_id}\t{stored.kind.value}\t{stored.finding.value}"
            f"\tsuggests {stored.suggested_group.value if stored.suggested_group else '-'}")
    return cli.emit(args, {"step": render_values(stored)}, text, out)


def _analyse_case(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = DiscrepancyStore(store)
    case = area.get_case(args.case_id)
    analysis = area.analysis(args.case_id)
    sla = dc.sla(case, now=cli.moment_or_now(args.as_of, "as_of"))
    causes = ",".join(f"{cause.cause.value}:{cause.score}" for cause in analysis.causes)
    text = (f"{case.case_id}\tforward {analysis.forward_abo.value}"
            f"\treverse {analysis.reverse_abo.value}"
            f"\t{','.join(p.value for p in analysis.patterns)}"
            f"\tcauses {causes or '-'}"
            f"\tassigned {analysis.assigned_group.value if analysis.assigned_group else '-'}"
            f"\tred {analysis.components.red_cell_group}"
            f"\tplasma {analysis.components.plasma_group}"
            f"\tsteps {','.join(s.value for s in analysis.recommended_steps) or '-'}"
            f"\tsla {sla.state}")
    return cli.emit_verdict(args, _analysis_payload(case, analysis, sla), text, out,
                            ok=analysis.resolved)


def _resolve(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    case = DiscrepancyStore(store).resolve(
        args.case_id, BloodGroup.parse(args.group),
        at=cli.at_moment(args), actor=args.actor)
    return cli.emit(args, {"case": render_values(case)}, _case_line(case), out)


def _move(verb: str) -> cli.Handler:
    def move_handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        area = DiscrepancyStore(store)
        moves = {"begin": area.begin, "close": area.close,
                 "cancel": area.cancel}
        case = moves[verb](args.case_id, at=cli.at_moment(args), actor=args.actor)
        return cli.emit(args, {"case": render_values(case)}, _case_line(case), out)
    return move_handler


def _list_cases(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cases = DiscrepancyStore(store).list_cases(
        patient_ref=args.patient,
        status=cli.parse_or_none(dc.CaseStatus, args.status), **cli.page_kwargs(args))
    return cli.emit_records(args, "cases", cases, _case_line, "no cases", out=out)


def _overdue_cases(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    now = cli.moment_or_now(args.as_of, "as_of")
    cases = DiscrepancyStore(store).overdue(now=now)
    payload: dict[str, object] = {"count": len(cases),
                                  "cases": [render_values(c) for c in cases]}
    lines = [f"{_case_line(case)}\tdue {case.sla_due_at.isoformat()}" for case in cases]
    return cli.emit_verdict(args, payload, "\n".join(lines) or "no overdue cases",
                            out, ok=not cases)


AREA = cli.DbArea("discrepancy", register, cli.area_run(
    {"open": _open_case, "step": _step, "analyse": _analyse_case, "resolve": _resolve,
     "begin": _move("begin"), "close": _move("close"), "cancel": _move("cancel"),
     "list": _list_cases, "overdue": _overdue_cases}, "discrepancy_command"))
