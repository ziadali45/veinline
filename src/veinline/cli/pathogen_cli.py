"""Pathogen-reduction commands: treat, quality-check, summary.

``treat`` records one PRT treatment and caps the unit expiry.
``check`` records a post-treatment quality check (platelet yield
and/or haemolysis) and answers with the release assessment: exit 1
with the full payload when the unit is ineligible -- untreated, a
failed latest check, a non-releasable status, or expired -- so
scripts can branch on the code and still read why. ``summary``
aggregates the service, or with ``--unit`` shows one unit's
treatment state under the same exit rule. Unusable input exits 2
as everywhere else. Doses, yields, and percentages are exact
fractions beside a rounded decimal.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import pathogen
from veinline.blood import ComponentType
from veinline.cli import common as cli
from veinline.pathogen_store import PathogenStore, PathogenSummary, UnitPathogenDetail
from veinline.records import render_values
from veinline.store import Store


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _efficacy_payload(method: pathogen.PrtMethod) -> dict[str, object]:
    return {pathogen_class.value: {
        "log_reduction": _fraction(pathogen.log_reduction(method, pathogen_class)),
        "survival_fraction": _fraction(pathogen.survival_fraction(method, pathogen_class)),
    } for pathogen_class in pathogen.PathogenClass}


def _treatment_payload(treatment: pathogen.PathogenTreatment | None) -> dict[str, object] | None:
    if treatment is None:
        return None
    return render_values(treatment, dose_umol=_fraction(treatment.dose_umol),
                         energy_dose=_fraction(treatment.energy_dose),
                         illumination_minutes=_fraction(treatment.illumination_minutes),
                         efficacy=_efficacy_payload(treatment.method))


def _check_payload(check: pathogen.QualityCheck | None) -> dict[str, object] | None:
    if check is None:
        return None
    return render_values(check, pre_platelet_yield=_fraction(check.pre_platelet_yield),
                         post_platelet_yield=_fraction(check.post_platelet_yield),
                         haemolysis_percent=_fraction(check.haemolysis_percent),
                         yield_loss_percent=_fraction(check.yield_loss_percent))


def _detail_payload(detail: UnitPathogenDetail) -> dict[str, object]:
    unit, assessment = detail.unit, detail.assessment
    return {
        "unit_id": unit.unit_id, "component_type": unit.component_type.value,
        "status": unit.status.value, "volume_ml": unit.volume_ml,
        "expires_at": unit.expires_at.isoformat(),
        "applicable_methods": [method.value
                               for method in pathogen.applicable_methods(unit.component_type)],
        "treatment": _treatment_payload(detail.treatment),
        "latest_check": _check_payload(detail.latest_check),
        "verdict": ({"passed": detail.verdict.passed,
                     "reason_codes": list(detail.verdict.reason_codes)}
                    if detail.verdict is not None else None),
        "release": {"eligible": assessment.eligible,
                    "reason_codes": list(assessment.reason_codes)},
    }


def _detail_line(detail: UnitPathogenDetail) -> str:
    unit, treatment = detail.unit, detail.treatment
    treated = (f"{treatment.method.value} dose {treatment.dose_umol}umol"
               f" expiry {treatment.expiry_after.isoformat()}" if treatment else "untreated")
    verdict = detail.verdict
    checked = ("no quality check" if verdict is None
               else f"quality {'passed' if verdict.passed else 'failed'}")
    release = ("release eligible" if detail.assessment.eligible
               else f"not releasable: {', '.join(detail.assessment.reason_codes)}")
    return (f"{unit.unit_id}\t{unit.component_type.value}\t{unit.status.value}"
            f"\t{treated}\t{checked}\t{release}")


def _emit_detail(args: argparse.Namespace, detail: UnitPathogenDetail, out: TextIO,
                 *, exit_code: int | None = None) -> int:
    cli.emit(args, _detail_payload(detail), _detail_line(detail), out)
    if exit_code is not None:
        return exit_code
    return 0 if detail.assessment.eligible else 1


def _summary_payload(summary: PathogenSummary) -> dict[str, object]:
    return render_values(summary,
                         mean_yield_loss_percent=_fraction(summary.mean_yield_loss_percent),
                         max_haemolysis_percent=_fraction(summary.max_haemolysis_percent))


def _summary_line(summary: PathogenSummary) -> str:
    mean = summary.mean_yield_loss_percent
    mean_text = f"{mean}%" if mean is not None else "n/a"
    return (f"treatments {summary.total_treatments}\tchecks {summary.quality_checks}"
            f" ({summary.checks_passed} passed, {summary.checks_failed} failed,"
            f" {summary.treatments_without_check} without check)"
            f"\tmean yield loss {mean_text}\texpiry capped {summary.expiry_capped}"
            f"\treleasable {summary.releasable}")


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("pathogen", help="pathogen reduction treatment (PRT)")
    commands = parser.add_subparsers(dest="pathogen_command", required=True)
    treat = commands.add_parser("treat", help="record a PRT treatment for one unit")
    treat.add_argument("unit_id")
    treat.add_argument("--id", required=True, help="unique treatment identifier")
    treat.add_argument("--method", required=True,
                       help="amotosalen_uva, riboflavin_uv, or methylene_blue")
    treat.add_argument("--volume-ml", type=int, default=None,
                       help="treated volume; defaults to the unit volume")
    treat.add_argument("--illumination-minutes", required=True, help="exact decimal minutes")
    cli.add_mutation_arguments(treat)
    check = commands.add_parser("check", help="record a quality check; exit 1 if ineligible")
    check.add_argument("unit_id")
    check.add_argument("--id", required=True, help="unique quality-check identifier")
    check.add_argument("--pre-platelet-yield", default=None,
                       help="exact yield before treatment, 10^9 platelets")
    check.add_argument("--post-platelet-yield", default=None,
                       help="exact yield after treatment, 10^9 platelets")
    check.add_argument("--haemolysis-percent", default=None, help="exact decimal percent")
    cli.add_mutation_arguments(check)
    summary = commands.add_parser("summary", help="PRT summary, or one unit with --unit")
    summary.add_argument("--unit", default=None, help="show one unit; exit 1 if ineligible")
    summary.add_argument("--method", default=None)
    cli.add_component_type_argument(summary)
    cli.add_at_argument(summary)


def _optional_fraction(text: str | None, field: str) -> Fraction | None:
    return pathogen.parse_exact_fraction(text, field) if text is not None else None


def _treat(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    detail = PathogenStore(store).treat(
        args.id, args.unit_id, pathogen.PrtMethod.parse(args.method),
        volume_ml=args.volume_ml,
        illumination_minutes=pathogen.parse_exact_fraction(args.illumination_minutes,
                                                           "illumination_minutes"),
        treated_at=cli.at_moment(args), notes=args.notes, actor=args.actor)
    # Recording the treatment succeeded even though release still
    # waits on a quality check, so treat always exits 0.
    return _emit_detail(args, detail, out, exit_code=0)


def _check(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pathogen_store = PathogenStore(store)
    at = cli.at_moment(args)
    # An untreated unit is an ineligible answer, not an error: the
    # payload says why and which methods could treat it instead.
    untreated = pathogen_store.detail(args.unit_id, at)
    if untreated.treatment is None:
        return _emit_detail(args, untreated, out)
    detail = pathogen_store.record_quality_check(
        args.id, args.unit_id, checked_at=at,
        pre_platelet_yield=_optional_fraction(args.pre_platelet_yield, "pre_platelet_yield"),
        post_platelet_yield=_optional_fraction(args.post_platelet_yield, "post_platelet_yield"),
        haemolysis_percent=_optional_fraction(args.haemolysis_percent, "haemolysis_percent"),
        notes=args.notes, actor=args.actor)
    return _emit_detail(args, detail, out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pathogen_store = PathogenStore(store)
    at = cli.at_moment(args)
    if args.unit is not None:
        return _emit_detail(args, pathogen_store.detail(args.unit, at), out)
    summary = pathogen_store.summary(
        method=cli.parse_or_none(pathogen.PrtMethod, args.method),
        component_type=cli.parse_or_none(ComponentType, args.component_type), at=at)
    cli.emit(args, {"summary": _summary_payload(summary)}, _summary_line(summary), out)
    return 0


AREA = cli.DbArea("pathogen", register, cli.area_run(
    {"treat": _treat, "check": _check, "summary": _summary}, "pathogen_command"))
