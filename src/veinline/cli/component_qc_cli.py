"""Component QC sampling commands.

``sample`` records its verdict either way: a unit outside its
specification prints the full payload (every measurement against
its snapshotted limits) and exits 1, so scripts can alert on the
code while the evidence stays on record. ``summary`` judges a
month per component -- sampling plan against production, exact
pass rates against their 75%/90% criteria, capability indices --
and exits 1 while any standing needs attention. Unusable input
is exit 2; a state conflict (duplicate sample, unit already
sampled or not here to sample) is exit 1 via the typed codes.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import component_qc as qc
from veinline.blood import ComponentType
from veinline.cli import common as cli
from veinline.component_qc_store import ComponentQcStanding, ComponentQcStore
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import utc_now


def _parse_measure(text: str) -> tuple[qc.QcParameter, Fraction]:
    name, equals, value = text.partition("=")
    if not equals or not name.strip() or not value.strip():
        reject(f"measure {text!r} is not spelled parameter=value", "bad_measure")
    parameter = qc.QcParameter.parse(name)
    return parameter, cli.exact_fraction(value, parameter.value)


def _sample(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    qc_store = ComponentQcStore(store)
    record = qc_store.record_sample(
        args.id, args.unit, cli.moment_or_now(args.sampled_at, "sampled_at"),
        measurements=tuple(_parse_measure(text) for text in args.measure),
        actor=args.actor, notes=args.notes)
    measurements = [render_values(item, unit=item.parameter.unit_label)
                    for item in qc_store.measurements_for(record.sample_id)]
    passed_count = sum(1 for item in measurements if item["passed"])
    payload: dict[str, object] = {"sample": render_values(
        record, passed=record.outcome is qc.SampleOutcome.PASS,
        measurements=measurements)}
    text = (f"{record.sample_id}\t{record.unit_id}\t{record.component_type.value}"
            f"\t{record.outcome.value}\t{passed_count}/{len(measurements)}"
            " parameters in specification")
    if record.reason_codes:
        text += f"\t{', '.join(record.reason_codes)}"
    cli.emit(args, payload, text, out)
    return 0 if record.outcome is qc.SampleOutcome.PASS else 1


def _parameter_entry(item: qc.ParameterSummary) -> dict[str, object]:
    return {
        "parameter": item.parameter.value, "unit": item.parameter.unit_label,
        "lower_limit": str(item.lower_limit) if item.lower_limit is not None else None,
        "upper_limit": str(item.upper_limit) if item.upper_limit is not None else None,
        "criterion": cli.fraction_payload(item.criterion, decimal=True),
        "tested": item.tested, "passed": item.passed, "failed": item.failed,
        "pass_rate": cli.decimal_fraction_payload(item.pass_rate),
        "criterion_met": item.criterion_met,
        "mean": cli.decimal_fraction_payload(item.mean),
        "sample_variance": cli.decimal_fraction_payload(item.sample_variance),
        "minimum": str(item.minimum) if item.minimum is not None else None,
        "maximum": str(item.maximum) if item.maximum is not None else None,
        "cp": item.cp, "cpk": item.cpk, "capability": item.capability}


def _standing_entry(standing: ComponentQcStanding) -> dict[str, object]:
    plan = standing.plan
    return {
        "component_type": standing.component_type.value,
        "production": plan.production, "required": plan.required,
        "sampled": plan.sampled, "shortfall": plan.shortfall,
        "sampled_fraction": cli.decimal_fraction_payload(plan.sampled_fraction),
        "plan_met": plan.met, "needs_attention": standing.needs_attention,
        "criterion_failures": standing.criterion_failures,
        "reason_codes": list(standing.reason_codes),
        "parameters": [_parameter_entry(item) for item in standing.parameters]}


def _parameter_line(item: qc.ParameterSummary) -> str:
    rate = str(item.pass_rate) if item.pass_rate is not None else "-"
    mean = str(item.mean) if item.mean is not None else "-"
    cpk = f"{item.cpk:.3f}" if item.cpk is not None else "-"
    verdict = ("criterion met" if item.criterion_met else
               "criterion missed" if item.criterion_met is False else "not assessed")
    return (f"  {item.parameter.value}\t{item.passed}/{item.tested} in specification"
            f"\tpass rate {rate} vs criterion {item.criterion}\t{verdict}"
            f"\tmean {mean} {item.parameter.unit_label}\tcpk {cpk} {item.capability}")


def _standing_lines(standing: ComponentQcStanding) -> list[str]:
    plan = standing.plan
    state = "needs attention" if standing.needs_attention else "in control"
    reasons = f"\t{', '.join(standing.reason_codes)}" if standing.reason_codes else ""
    head = (f"{standing.component_type.value}\tproduction {plan.production}"
            f"\trequired {plan.required}\tsampled {plan.sampled}"
            f"\tshortfall {plan.shortfall}\t{state}{reasons}")
    return [head, *(_parameter_line(item) for item in standing.parameters)]


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    month = args.month or utc_now().strftime("%Y-%m")
    summary = ComponentQcStore(store).summary(month)
    wanted = cli.parse_or_none(ComponentType, args.component_type)
    standings = [item for item in summary.standings
                 if wanted is None or item.component_type is wanted]
    needs_attention = any(item.needs_attention for item in standings)
    payload: dict[str, object] = {
        "month": month,
        "standings": [_standing_entry(item) for item in standings],
        "count": len(standings),
        "production": sum(item.plan.production for item in standings),
        "required": sum(item.plan.required for item in standings),
        "sampled": sum(item.plan.sampled for item in standings),
        "needs_attention": needs_attention}
    lines = [line for item in standings for line in _standing_lines(item)]
    cli.emit(args, payload, "\n".join(lines), out)
    return 1 if needs_attention else 0


def register_component_qc(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("component-qc",
                            help="component QC sampling and monthly standing")
    component_qc = parser.add_subparsers(dest="component_qc_command", required=True)
    sample = component_qc.add_parser("sample", help="record a QC sample of one unit")
    sample.add_argument("--id", required=True)
    sample.add_argument("--unit", required=True)
    cli.add_datetime_argument(sample, "--sampled-at")
    sample.add_argument("--measure", action="append", required=True,
                        help="parameter=value exact, e.g. volume_ml=280; repeat per "
                             "parameter in the component's panel")
    cli.add_notes_argument(sample)
    summary = component_qc.add_parser("summary", help="monthly QC standing per component")
    summary.add_argument("--month", default=None, help="month, YYYY-MM (default: current)")
    cli.add_component_type_argument(summary)


_HANDLERS = {"sample": _sample, "summary": _summary}

AREA = cli.DbArea("component-qc", register_component_qc,
                  cli.area_run(_HANDLERS, "component_qc_command"))
