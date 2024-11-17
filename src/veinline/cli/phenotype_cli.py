"""Donor phenotyping, rare-donor registry, and recruitment commands."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_datetime_argument,
    add_notes_argument,
    add_page_arguments,
    emit,
    emit_listing,
    log,
    moment_or_now,
)
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import (
    DonorPhenotype,
    PhenotypedDonor,
    PhenotypeMethod,
    classify_rare,
    phenotype_completeness,
)
from veinline.timeutil import parse_date_or_none

if TYPE_CHECKING:
    from veinline.store import Store


def _phenotype_payload(phenotype: DonorPhenotype) -> dict[str, object]:
    completeness = phenotype_completeness(phenotype)
    classification = classify_rare(phenotype)
    return {
        "donor_id": phenotype.donor_id,
        "negative_antigens": list(phenotype.negative_antigens),
        "positive_antigens": list(phenotype.positive_antigens),
        "typed_antigens": list(phenotype.typed_antigens),
        "tested_at": phenotype.tested_at.isoformat(),
        "method": phenotype.method.value,
        "bombay": phenotype.bombay,
        "notes": phenotype.notes,
        "completeness": {"typed": completeness.typed, "total": completeness.total,
                         "percent": completeness.percent,
                         "missing": list(completeness.missing)},
        "rare": {"is_rare": classification.is_rare, "reasons": list(classification.reasons),
                 "labels": list(classification.labels)},
    }


def _phenotype_line(phenotype: DonorPhenotype) -> str:
    completeness = phenotype_completeness(phenotype)
    classification = classify_rare(phenotype)
    rare = f" rare {', '.join(classification.labels)}" if classification.is_rare else ""
    bombay = " Bombay" if phenotype.bombay else ""
    return (f"{phenotype.donor_id}\tnegative {','.join(phenotype.negative_antigens) or '-'}"
            f"\tpositive {','.join(phenotype.positive_antigens) or '-'}"
            f"\t{phenotype.method.value}\ttyped {completeness.typed}/{completeness.total}"
            f"{bombay}{rare}")


def _entry_payload(entry: PhenotypedDonor) -> dict[str, object]:
    return {**_phenotype_payload(entry.phenotype), "blood_group": entry.blood_group.value,
            "active": entry.active}


def _entry_line(entry: PhenotypedDonor) -> str:
    labels = ", ".join(entry.classification.labels) or "-"
    state = "active" if entry.active else "inactive"
    negatives = ",".join(entry.phenotype.negative_antigens) or "-"
    return f"{entry.donor_id}\t{entry.blood_group.value}\t{state}\tnegative {negatives}\t{labels}"


def _add_antigen_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--antigen", action="append", default=[],
                        help="required antigen-negative; repeat per antigen")
    parser.add_argument("--blood-group", default=None)
    parser.add_argument("--on", default=None, help="activity date, YYYY-MM-DD")
    add_page_arguments(parser)


def register(sub: SubParsers) -> None:
    phenotype = sub.add_parser("phenotype", help="donor phenotyping and rare donors")
    phenotype_sub = phenotype.add_subparsers(dest="phenotype_command", required=True)
    record = phenotype_sub.add_parser("record", help="record a donor phenotype panel")
    record.add_argument("donor_id")
    record.add_argument("--negative", action="append", default=[],
                        help="antigen tested negative; repeat per antigen")
    record.add_argument("--positive", action="append", default=[],
                        help="antigen tested positive; repeat per antigen")
    record.add_argument("--method", default="serology", help="serology or genotype")
    add_datetime_argument(record, "--tested-at")
    record.add_argument("--bombay", action="store_true",
                        help="record the Bombay (Oh) marker")
    record.add_argument("--correction-reason", default="",
                        help="required when correcting an established result")
    add_notes_argument(record)
    show = phenotype_sub.add_parser("show", help="show one donor phenotype")
    show.add_argument("donor_id")
    rare = phenotype_sub.add_parser("rare-donors", help="list the rare-donor registry")
    _add_antigen_arguments(rare)
    rare.add_argument("--active-only", action="store_true",
                      help="only donors recruitable on the --on date")
    match = phenotype_sub.add_parser("match", help="find donors to recruit for a patient")
    _add_antigen_arguments(match)
    coverage = phenotype_sub.add_parser("coverage", help="phenotyping coverage by antigen")
    coverage.add_argument("--on", default=None, help="activity date, YYYY-MM-DD")


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    phenotypes = PhenotypeStore(store)
    if args.phenotype_command == "record":
        recorded = phenotypes.record_phenotype(
            DonorPhenotype(donor_id=args.donor_id, negative_antigens=tuple(args.negative),
                           positive_antigens=tuple(args.positive),
                           tested_at=moment_or_now(args.tested_at, "tested-at"),
                           method=PhenotypeMethod.parse(args.method), bombay=args.bombay,
                           notes=args.notes),
            actor=args.actor, correction_reason=args.correction_reason)
        log.info("phenotype.recorded", donor_id=recorded.donor_id, actor=args.actor)
        emit(args, {"phenotype": _phenotype_payload(recorded)},
             f"recorded phenotype {_phenotype_line(recorded)}", out)
        return 0
    if args.phenotype_command == "show":
        phenotype = phenotypes.get_phenotype(args.donor_id)
        emit(args, {"phenotype": _phenotype_payload(phenotype)}, _phenotype_line(phenotype), out)
        return 0
    if args.phenotype_command == "coverage":
        return _run_coverage(args, phenotypes, out)
    group = BloodGroup.parse(args.blood_group) if args.blood_group else None
    on = parse_date_or_none(args.on, "on")
    if args.phenotype_command == "rare-donors":
        entries = phenotypes.rare_donors(required_antigens=tuple(args.antigen),
                                         blood_group=group, active_only=args.active_only,
                                         on=on, limit=args.limit, offset=args.offset)
        emit_listing(args, "rare_donors", [_entry_payload(entry) for entry in entries],
                     [_entry_line(entry) for entry in entries], "no rare donors registered",
                     out=out)
        return 0
    # match: no recruitable donor is a negative answer (exit 1) with
    # the same payload, so callers can script the shortage.
    entries = phenotypes.match_donors(tuple(args.antigen), blood_group=group, on=on,
                                      limit=args.limit, offset=args.offset)
    payload: dict[str, object] = {
        "required_antigens": list(args.antigen),
        "blood_group": group.value if group else None,
        "donors": [_entry_payload(entry) for entry in entries], "count": len(entries),
    }
    lines = [_entry_line(entry) for entry in entries]
    emit(args, payload, "\n".join(lines) or "no matching donors", out)
    return 0 if entries else 1


def _run_coverage(args: argparse.Namespace, phenotypes: PhenotypeStore, out: TextIO) -> int:
    coverage = phenotypes.coverage(on=parse_date_or_none(args.on, "on"))
    payload: dict[str, object] = {
        "active_donors": coverage.active_donors, "typed_donors": coverage.typed_donors,
        "rare_donors": coverage.rare_donors, "percent_typed": coverage.percent_typed,
        "by_antigen": [{"antigen": item.antigen, "typed_donors": item.typed_donors,
                        "negative_donors": item.negative_donors,
                        "percent_typed": item.percent_typed} for item in coverage.by_antigen],
    }
    header = (f"typed {coverage.typed_donors}/{coverage.active_donors} active donors"
              f" ({coverage.percent_typed}%), {coverage.rare_donors} rare")
    lines = [header] + [f"{item.antigen}\ttyped {item.typed_donors}"
                        f"\tnegative {item.negative_donors}\t{item.percent_typed}%"
                        for item in coverage.by_antigen]
    emit(args, payload, "\n".join(lines), out)
    return 0


AREA = DbArea("phenotype", register, run)
