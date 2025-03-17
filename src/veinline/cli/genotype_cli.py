"""Molecular genotyping commands: panel, prediction, discrepancies."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_datetime_argument,
    add_notes_argument,
    add_page_arguments,
    emit,
    emit_scoped_listing,
    log,
    moment_or_now,
)
from veinline.genotyping import (
    GenotypePanel,
    PredictedPhenotype,
    VariantFlag,
    parse_allele_call,
    predict_phenotype,
)
from veinline.genotyping_store import DonorDiscrepancyReport, GenotypedDonor, GenotypingStore
from veinline.phenotypes import classify_rare
from veinline.timeutil import parse_date_or_none

if TYPE_CHECKING:
    from veinline.store import Store


def _flag_payload(flag: VariantFlag) -> dict[str, object]:
    return {"code": flag.code, "label": flag.label, "gene": flag.gene.value,
            "alleles": list(flag.alleles)}


def _panel_payload(panel: GenotypePanel) -> dict[str, object]:
    return {
        "donor_id": panel.donor_id,
        "calls": [{"gene": call.gene.value, "alleles": list(call.alleles),
                   "homozygous": call.homozygous} for call in panel.calls],
        "tested_at": panel.tested_at.isoformat(), "assay": panel.assay, "notes": panel.notes,
    }


def _predicted_payload(predicted: PredictedPhenotype, panel: GenotypePanel) -> dict[str, object]:
    rare = classify_rare(predicted.as_phenotype(panel.tested_at))
    group = predicted.blood_group
    return {
        "donor_id": predicted.donor_id,
        "tested_genes": [gene.value for gene in predicted.tested_genes],
        "abo_group": predicted.abo_group.value if predicted.abo_group else None,
        "a_subgroup": predicted.a_subgroup, "d_positive": predicted.d_positive,
        "d_expression": predicted.d_expression,
        "predicted_blood_group": group.value if group else None,
        "positive_antigens": list(predicted.positive_antigens),
        "negative_antigens": list(predicted.negative_antigens),
        "antigen_negative_set": sorted(predicted.antigen_negative_set),
        "variant_flags": [_flag_payload(flag) for flag in predicted.variant_flags],
        "rare": {"is_rare": rare.is_rare, "reasons": list(rare.reasons),
                 "labels": list(rare.labels)},
    }


def _panel_line(panel: GenotypePanel) -> str:
    calls = "; ".join(f"{call.gene.value} {'/'.join(call.alleles)}" for call in panel.calls)
    return f"{panel.donor_id}\t{calls}\t{panel.assay}"


def _predicted_line(predicted: PredictedPhenotype) -> str:
    group = predicted.blood_group.value if predicted.blood_group else "-"
    flags = ",".join(flag.code for flag in predicted.variant_flags) or "-"
    return (f"{predicted.donor_id}\tpredicted {group}"
            f"\tnegative {','.join(predicted.negative_antigens) or '-'}"
            f"\tpositive {','.join(predicted.positive_antigens) or '-'}\tvariants {flags}")


def _report_payload(report: DonorDiscrepancyReport) -> dict[str, object]:
    return {
        "donor_id": report.donor_id, "blood_group": report.blood_group.value,
        "has_recorded_phenotype": report.has_recorded_phenotype,
        "unexplained": report.unexplained,
        "discrepancies": [{"field": item.field, "kind": item.kind, "serology": item.serology,
                           "genotype": item.genotype, "explained": item.explained,
                           "explanation": item.explanation}
                          for item in report.discrepancies],
    }


def _entry_payload(entry: GenotypedDonor) -> dict[str, object]:
    return {"donor_id": entry.donor_id, "blood_group": entry.blood_group.value,
            "active": entry.active,
            "predicted": _predicted_payload(entry.predicted, entry.panel)}


def register(sub: SubParsers) -> None:
    genotype = sub.add_parser("genotype", help="molecular blood group genotyping")
    genotype_sub = genotype.add_subparsers(dest="genotype_command", required=True)
    record = genotype_sub.add_parser("record", help="record a donor genotype panel")
    record.add_argument("donor_id")
    record.add_argument("--call", action="append", default=[], metavar="GENE=A/B",
                        help="diploid allele call, e.g. FY=01/02N.01; repeat per gene")
    add_datetime_argument(record, "--tested-at")
    record.add_argument("--assay", default="blood_group_genotyping_panel")
    record.add_argument("--correction-reason", default="",
                        help="required when correcting an established call")
    add_notes_argument(record)
    for verb, help_text in (("show", "show one donor genotype panel"),
                            ("predict", "show the phenotype a panel predicts")):
        parser = genotype_sub.add_parser(verb, help=help_text)
        parser.add_argument("donor_id")
    discrepancies = genotype_sub.add_parser(
        "discrepancies", help="serology-vs-genotype discrepancies (exit 1 when found)")
    discrepancies.add_argument("donor_id", nargs="?", default=None)
    add_page_arguments(discrepancies)
    variants = genotype_sub.add_parser("variant-donors", help="donors carrying a variant flag")
    variants.add_argument("--variant", required=True,
                          help="weak_d, partial_d, del_d, fy_gata_silencing, weak_fyb, "
                               "or abo_a2_subgroup")
    variants.add_argument("--antigen", action="append", default=[],
                          help="also require predicted antigen-negative; repeat per antigen")
    variants.add_argument("--active-only", action="store_true",
                          help="only donors recruitable on the --on date")
    variants.add_argument("--on", default=None, help="activity date, YYYY-MM-DD")
    add_page_arguments(variants)


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    genotypes = GenotypingStore(store)
    if args.genotype_command == "record":
        recorded = genotypes.record_panel(
            GenotypePanel(donor_id=args.donor_id,
                          calls=tuple(parse_allele_call(text) for text in args.call),
                          tested_at=moment_or_now(args.tested_at, "tested-at"),
                          assay=args.assay, notes=args.notes),
            actor=args.actor, correction_reason=args.correction_reason)
        log.info("genotype.recorded", donor_id=recorded.donor_id, actor=args.actor)
        predicted = predict_phenotype(recorded)
        emit(args, {"genotype": _panel_payload(recorded),
                    "predicted": _predicted_payload(predicted, recorded)},
             f"recorded genotype {_panel_line(recorded)}\n{_predicted_line(predicted)}", out)
        return 0
    if args.genotype_command == "show":
        panel = genotypes.get_panel(args.donor_id)
        emit(args, {"genotype": _panel_payload(panel)}, _panel_line(panel), out)
        return 0
    if args.genotype_command == "predict":
        panel = genotypes.get_panel(args.donor_id)
        predicted = predict_phenotype(panel)
        emit(args, {"predicted": _predicted_payload(predicted, panel)},
             _predicted_line(predicted), out)
        return 0
    if args.genotype_command == "discrepancies":
        return _run_discrepancies(args, genotypes, out)
    entries = genotypes.donors_by_variant(
        args.variant, required_antigens=tuple(args.antigen), active_only=args.active_only,
        on=parse_date_or_none(args.on, "on"), limit=args.limit, offset=args.offset)
    lines = [f"{entry.donor_id}\t{entry.blood_group.value}\t"
             f"{'active' if entry.active else 'inactive'}\t{_predicted_line(entry.predicted)}"
             for entry in entries]
    emit_scoped_listing(args, "donors", [_entry_payload(entry) for entry in entries], lines,
                        f"no donors with variant {args.variant}", out=out, variant=args.variant)
    return 0


def _run_discrepancies(args: argparse.Namespace, genotypes: GenotypingStore,
                       out: TextIO) -> int:
    reports = genotypes.discrepancy_report(args.donor_id, limit=args.limit, offset=args.offset)
    found = sum(len(report.discrepancies) for report in reports)
    payload = {"reports": [_report_payload(report) for report in reports],
               "count": len(reports), "discrepancy_count": found,
               "unexplained_count": sum(report.unexplained for report in reports)}
    lines = [f"{report.donor_id}\t{item.field}\t{item.kind}\tserology {item.serology}"
             f"\tgenotype {item.genotype}\t{'explained' if item.explained else 'UNEXPLAINED'}"
             f"\t{item.explanation}"
             for report in reports for item in report.discrepancies]
    emit(args, payload, "\n".join(lines) or "no discrepancies", out)
    # A discrepancy is a negative answer with the full payload, so a
    # caller can script the follow-up; explained ones still count.
    return 1 if found else 0


AREA = DbArea("genotype", register, run)
