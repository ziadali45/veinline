"""Donor phenotyping, rare-donor registry, and recruitment commands."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_datetime_argument,
    add_notes_argument,
    emit,
    log,
    moment_or_now,
)
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import (
    DonorPhenotype,
    PhenotypeMethod,
    classify_rare,
    phenotype_completeness,
)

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
    # show
    phenotype = phenotypes.get_phenotype(args.donor_id)
    emit(args, {"phenotype": _phenotype_payload(phenotype)}, _phenotype_line(phenotype), out)
    return 0


AREA = DbArea("phenotype", register, run)
