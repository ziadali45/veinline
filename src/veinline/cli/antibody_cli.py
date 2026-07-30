"""Antibody investigation commands: open, cell, analyse, conclude.

``open`` starts a case against one sample, ``cell`` records panel
cells with their antigen doses, ``analyse`` answers the live rule-out
and identification verdict (exit 1 while reactive cells are
unexplained or nothing is identified on a reactive panel), and
``conclude`` signs the case off and writes the permanent historical
record. ``history`` answers the evanescence question for a patient --
which antigen-negative units stay required whatever the latest screen
showed -- and exits 1 while any requirement stands. Bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import antibody as ab
from veinline.antibody_store import AntibodyStore
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date

_ANTIGENS = ", ".join(ab.ANTIGEN_ORDER)


def _antigen_list(text: str | None) -> tuple[str, ...]:
    if not text:
        return ()
    return tuple(part.strip() for part in text.split(",") if part.strip())


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "antibody",
                                 "red-cell antibody investigation")
    open_case = commands.add_parser("open", help="open an investigation case")
    open_case.add_argument("case_id")
    cli.add_patient_ref_argument(open_case)
    open_case.add_argument("--sample", required=True, help="sample identifier")
    open_case.add_argument("--screen", required=True,
                           help="positive, negative, or inconclusive")
    cli.add_mutation_arguments(open_case)
    cell = commands.add_parser("cell", help="record one panel cell")
    cell.add_argument("case_id")
    cell.add_argument("cell_id")
    cell.add_argument("--homozygous", default="",
                      help=f"double-dose antigens, comma-separated: {_ANTIGENS}")
    cell.add_argument("--heterozygous", default="",
                      help="single-dose antigens, comma-separated")
    cell.add_argument("--grade", type=int, required=True,
                      help="antiglobulin reaction grade 0..4")
    cell.add_argument("--enzyme-grade", type=int, default=None,
                      help="enzyme-phase reaction grade 0..4")
    cli.add_mutation_arguments(cell)
    analyse = commands.add_parser(
        "analyse", help="rule-out and identification verdict; exit 1 unresolved")
    analyse.add_argument("case_id")
    conclude = commands.add_parser(
        "conclude", help="sign off specificities; writes permanent history")
    conclude.add_argument("case_id")
    conclude.add_argument("--specificities", default="",
                          help="antigens concluded, comma-separated; "
                               "empty concludes no antibody identified")
    cli.add_mutation_arguments(conclude)
    for verb, help_text in (("inconclusive", "mark the panel inconclusive"),
                            ("resume", "return an inconclusive case to work"),
                            ("close", "close a concluded or inconclusive case"),
                            ("cancel", "cancel an open investigation")):
        command = commands.add_parser(verb, help=help_text)
        command.add_argument("case_id")
        cli.add_mutation_arguments(command)
    history = commands.add_parser(
        "history", help="permanent historical antibodies; exit 1 if units "
                        "must be antigen-negative")
    cli.add_patient_ref_argument(history)
    record = commands.add_parser(
        "history-record", help="record a specificity identified elsewhere")
    record.add_argument("history_id")
    cli.add_patient_ref_argument(record)
    record.add_argument("--specificity", required=True,
                        help=f"antigen: {_ANTIGENS}")
    record.add_argument("--first-identified", required=True,
                        help="date first identified, YYYY-MM-DD")
    record.add_argument("--source-case", default="",
                        help="case that identified it, if known")
    cli.add_mutation_arguments(record)
    listing = commands.add_parser("list", help="list investigation cases")
    listing.add_argument("--patient", default=None, help="patient reference")
    listing.add_argument("--status", default=None,
                         help="open, investigating, concluded, inconclusive, "
                              "closed, or cancelled")
    cli.add_page_arguments(listing)


def _case_line(case: ab.InvestigationCase) -> str:
    return (f"{case.case_id}\t{case.patient_ref}\tsample {case.sample_id}"
            f"\tscreen {case.screen_result.value}\t{case.status.value}")


def _open(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    case = ab.InvestigationCase(
        case_id=args.case_id, patient_ref=args.ref, sample_id=args.sample,
        screen_result=ab.ScreenResult.parse(args.screen),
        opened_on=at.date(), actor=args.actor, notes=args.notes)
    stored = AntibodyStore(store).open_case(case, at=at, actor=args.actor)
    return cli.emit(args, {"case": render_values(stored)},
                    _case_line(stored), out)


def _cell(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cell = ab.PanelCell(
        case_id=args.case_id, cell_id=args.cell_id,
        homozygous_antigens=_antigen_list(args.homozygous),
        heterozygous_antigens=_antigen_list(args.heterozygous),
        grade=args.grade, enzyme_grade=args.enzyme_grade,
        actor=args.actor, notes=args.notes)
    stored = AntibodyStore(store).add_cell(
        cell, at=cli.at_moment(args), actor=args.actor)
    text = (f"{stored.case_id}\tcell {stored.cell_id}\tgrade {stored.grade}"
            f"\tenzyme {stored.enzyme_grade}")
    return cli.emit(args, {"cell": render_values(stored)}, text, out)


def _evidence_payload(item: ab.SpecificityEvidence) -> dict[str, object]:
    return {"antigen": item.antigen, "specificity": item.specificity,
            "verdict": item.verdict.value,
            "reactive_positive": item.reactive_positive,
            "nonreactive_positive": item.nonreactive_positive,
            "reactive_negative": item.reactive_negative,
            "nonreactive_negative": item.nonreactive_negative,
            "rule_out_cells": list(item.rule_out_cells),
            "p_value": cli.fraction_payload(item.p_value, decimal=True),
            "dosage_effect": item.dosage_effect,
            "dosage_sensitive": item.antigen in ab.DOSAGE_SENSITIVE}


def _analyse(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = AntibodyStore(store)
    case = area.get_case(args.case_id)
    analysis = area.analysis(args.case_id)
    payload: dict[str, object] = {
        "case": render_values(case),
        "identified": [ab.specificity_name(name)
                       for name in analysis.identified],
        "probable": [ab.specificity_name(name) for name in analysis.probable],
        "candidates": list(analysis.candidates),
        "ruled_out": list(analysis.ruled_out),
        "unexcluded": list(analysis.unexcluded),
        "unexplained_cells": list(analysis.unexplained_cells),
        "reactive_cells": analysis.reactive_cells,
        "total_cells": analysis.total_cells,
        "reason_codes": list(analysis.reason_codes),
        "evidence": [_evidence_payload(item) for item in analysis.evidence
                     if item.verdict is not ab.Verdict.RULED_OUT],
    }
    text = (f"{case.case_id}\tidentified "
            f"{','.join(analysis.identified) or '-'}"
            f"\tcandidates {','.join(analysis.candidates) or '-'}"
            f"\truled out {len(analysis.ruled_out)}"
            f"\tunexplained {','.join(analysis.unexplained_cells) or '-'}")
    resolved = bool(analysis.identified) and not analysis.unexplained_cells
    return cli.emit_verdict(args, payload, text, out, ok=resolved)


def _conclude(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = AntibodyStore(store)
    concluded = area.conclude(
        args.case_id, _antigen_list(args.specificities),
        at=cli.at_moment(args), actor=args.actor, notes=args.notes)
    case = area.get_case(args.case_id)
    payload: dict[str, object] = {"conclusion": render_values(concluded),
               "case": render_values(case),
               "antigen_negative_required":
                   list(concluded.antigen_negative_required)}
    named = ",".join(ab.specificity_name(name)
                     for name in concluded.specificities)
    text = (f"{concluded.case_id}\t{named or 'no antibody identified'}"
            f"\tsignificant {concluded.clinically_significant}"
            f"\tantigen-negative "
            f"{','.join(concluded.antigen_negative_required) or '-'}")
    return cli.emit(args, payload, text, out)


def _move(verb: str) -> cli.Handler:
    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        area = AntibodyStore(store)
        moves = {"inconclusive": area.mark_inconclusive,
                 "resume": area.resume, "close": area.close_case,
                 "cancel": area.cancel_case}
        case = moves[verb](args.case_id, at=cli.at_moment(args),
                           actor=args.actor)
        return cli.emit(args, {"case": render_values(case)},
                        _case_line(case), out)
    return handler


def _history(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    area = AntibodyStore(store)
    records = area.history(args.ref)
    required = area.antigen_negative_requirements(args.ref)
    payload: dict[str, object] = {
        "patient_ref": args.ref,
        "history": [render_values(record) for record in records],
        "antigen_negative_required": list(required)}
    lines = [f"{args.ref}\t{ab.specificity_name(record.specificity)}"
             f"\tsince {record.first_identified_on.isoformat()}"
             f"\tsignificant {record.clinically_significant}"
             for record in records]
    text = "\n".join(lines) or f"{args.ref}\tno historical antibodies"
    return cli.emit_verdict(args, payload, text, out, ok=not required)


def _history_record(args: argparse.Namespace, store: Store,
                    out: TextIO) -> int:
    record = ab.HistoricalAntibody(
        history_id=args.history_id, patient_ref=args.ref,
        specificity=args.specificity,
        first_identified_on=parse_date(args.first_identified,
                                       "first_identified"),
        source_case_id=args.source_case, actor=args.actor, notes=args.notes)
    stored = AntibodyStore(store).record_history(
        record, at=cli.at_moment(args), actor=args.actor)
    text = (f"{stored.patient_ref}\t{ab.specificity_name(stored.specificity)}"
            f"\tsince {stored.first_identified_on.isoformat()}")
    return cli.emit(args, {"history": render_values(stored)}, text, out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    cases = AntibodyStore(store).list_cases(
        patient_ref=args.patient,
        status=cli.parse_or_none(ab.CaseStatus, args.status),
        **cli.page_kwargs(args))
    return cli.emit_records(args, "cases", cases, _case_line,
                            "no cases", out=out)


AREA = cli.DbArea("antibody", register, cli.area_run(
    {"open": _open, "cell": _cell, "analyse": _analyse,
     "conclude": _conclude, "inconclusive": _move("inconclusive"),
     "resume": _move("resume"), "close": _move("close"),
     "cancel": _move("cancel"), "history": _history,
     "history-record": _history_record, "list": _list},
    "antibody_command"))
