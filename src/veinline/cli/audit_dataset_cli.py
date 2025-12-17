"""National audit dataset commands: submit, validate, benchmark.

``submit`` stores the return and exits 1 when it is incomplete;
``validate`` re-derives that verdict from stored rows; ``benchmark``
exits 1 for an outlier or an incomplete return. All three print
their full payload either way, so a scheduler can alert on the exit
code and a human can read why. Unusable input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import audit_dataset as ad
from veinline.audit_dataset_store import AuditDatasetStore
from veinline.cli import common
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date


def _report_payload(report: ad.ValidationReport) -> dict[str, object]:
    return {"submission_id": report.submission_id, "complete": report.complete,
            "completeness": common.fraction_payload(report.completeness, decimal=True),
            "missing_fields": list(report.missing_fields), "issues": list(report.issues)}


def _report_line(report: ad.ValidationReport) -> str:
    verdict = "complete" if report.complete else "incomplete: " + ", ".join(report.issues)
    return f"{report.submission_id}\tcompleteness {report.completeness}\t{verdict}"


def _submission_line(item: ad.AuditDatasetSubmission) -> str:
    return (f"{item.submission_id}\t{item.site_code}\t{item.indicator.value}"
            f"\t{item.period_start}..{item.period_end}"
            f"\t{item.numerator}/{item.denominator} = {item.rate}")


def register(sub: common.SubParsers) -> None:
    commands = common.command_group(
        sub, "audit-dataset", "national transfusion audit dataset submissions")
    submit = commands.add_parser("submit", help="submit one site return for a period")
    submit.add_argument("--id", required=True)
    submit.add_argument("--site", required=True, help="site code returning the data")
    submit.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    submit.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    submit.add_argument("--indicator", required=True,
                        help=", ".join(item.value for item in ad.AuditIndicator))
    for flag in ("eligible", "excluded", "denominator", "numerator"):
        submit.add_argument(f"--{flag}", type=int, required=True)
    submit.add_argument("--field", action="append", required=True,
                        help="field=present_count per required field, repeated: "
                             + ", ".join(ad.FIELD_WEIGHTS))
    common.add_datetime_argument(submit, "--submitted-at")
    common.add_notes_argument(submit)
    validate = commands.add_parser("validate", help="completeness verdict on a return")
    validate.add_argument("submission_id")
    benchmark = commands.add_parser("benchmark", help="site vs same-period peers")
    benchmark.add_argument("submission_id")
    listing = commands.add_parser("list", help="list dataset submissions")
    listing.add_argument("--site", default=None)
    listing.add_argument("--indicator", default=None)
    common.add_page_arguments(listing)


def _parse_field(submission_id: str, eligible: int, text: str) -> ad.FieldCompleteness:
    name, separator, count = text.partition("=")
    if not separator or not name.strip() or not count.strip().lstrip("-").isdigit():
        reject(f"field {text!r} is not field=present_count", "bad_field_count")
    return ad.FieldCompleteness(submission_id, name.strip(), int(count), eligible)


def _submit(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    submission = ad.AuditDatasetSubmission(
        args.id, args.site, parse_date(args.period_start, "period-start"),
        parse_date(args.period_end, "period-end"), ad.AuditIndicator.parse(args.indicator),
        args.eligible, args.excluded, args.denominator, args.numerator,
        common.moment_or_now(args.submitted_at, "submitted-at"), args.actor,
        notes=args.notes)
    fields = tuple(_parse_field(args.id, args.eligible, text) for text in args.field)
    stored, report = AuditDatasetStore(store).submit(submission, fields, actor=args.actor)
    common.log.info("audit_dataset.submitted", submission_id=stored.submission_id,
                    site_code=stored.site_code, complete=report.complete)
    payload: dict[str, object] = {"submission": render_values(stored),
                                  "validation": _report_payload(report)}
    common.emit(args, payload, _submission_line(stored) + "\n" + _report_line(report), out)
    return 0 if report.complete else 1


def _validate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = AuditDatasetStore(store).validate(args.submission_id)
    common.emit(args, {"validation": _report_payload(report)}, _report_line(report), out)
    return 0 if report.complete else 1


def _benchmark(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = AuditDatasetStore(store).benchmark(args.submission_id)
    funnel = result.funnel
    payload: dict[str, object] = {
        "submission_id": result.submission_id, "site_code": result.site_code,
        "indicator": result.indicator.value,
        "rate": common.fraction_payload(result.rate, decimal=True),
        "pooled_rate": common.fraction_payload(result.pooled_rate, decimal=True),
        "median_rate": common.fraction_payload(result.median_rate, decimal=True),
        "first_quartile": common.fraction_payload(result.first_quartile, decimal=True),
        "third_quartile": common.fraction_payload(result.third_quartile, decimal=True),
        "percentile": common.fraction_payload(result.percentile, decimal=True),
        "rank": result.rank, "peers": result.peers,
        "excluded_peers": result.excluded_peers,
        "completeness": common.fraction_payload(result.completeness, decimal=True),
        "funnel": {"denominator": funnel.denominator,
                   "lower_95": common.fraction_payload(funnel.lower_95, decimal=True),
                   "upper_95": common.fraction_payload(funnel.upper_95, decimal=True),
                   "lower_998": common.fraction_payload(funnel.lower_998, decimal=True),
                   "upper_998": common.fraction_payload(funnel.upper_998, decimal=True)},
        "flag": result.flag.value, "adverse": result.adverse,
        "needs_attention": result.needs_attention}
    text = (f"{result.site_code}\t{result.indicator.value}\trate {result.rate}"
            f"\tpooled {result.pooled_rate}\tmedian {result.median_rate}"
            f"\tpercentile {result.percentile}\trank {result.rank}/{result.peers}"
            f"\t{result.flag.value}" + ("\tadverse" if result.adverse else "")
            + f"\texcluded peers {result.excluded_peers}")
    common.emit(args, payload, text, out)
    return 1 if result.needs_attention else 0


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    listed = AuditDatasetStore(store).list_submissions(
        site_code=args.site,
        indicator=common.parse_or_none(ad.AuditIndicator, args.indicator),
        **common.page_kwargs(args))
    return common.emit_records(args, "submissions", listed, _submission_line,
                               "no audit dataset submissions found", out=out)


AREA = common.DbArea("audit-dataset", register, common.area_run(
    {"submit": _submit, "validate": _validate, "benchmark": _benchmark, "list": _list},
    "audit-dataset_command"))
