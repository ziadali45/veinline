"""Lookback, antibody, and summary handlers for the test command."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.cli.common import emit, emit_records
from veinline.lookback_store import LookbackCase, LookbackStore
from veinline.records import render_values
from veinline.testing_reports import donor_antibodies, testing_summary
from veinline.timeutil import parse_datetime

if TYPE_CHECKING:
    from veinline.store import Store


def _case_line(case: LookbackCase) -> str:
    case_head = f"{case.case_id}\t{case.status}\t{case.priority}\t{case.test_code.value}"
    return f"{case_head}\tprior={case.prior_donation_id} ({case.prior_donation_status})"


def lookback_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    lookbacks = LookbackStore(store)
    if args.lookback_command == "list":
        cases = lookbacks.list_cases(
            status=args.status, donor_id=args.donor, limit=args.limit, offset=args.offset
        )
        emit_records(args, "cases", cases, _case_line, "no lookback cases", out=out)
        return 0
    resolution = lookbacks.resolve_case(
        args.case_id,
        outcome=args.outcome,
        actor=args.actor,
        notes=args.notes,
        resolved_at=parse_datetime(args.at, "at") if args.at else None,
    )
    resolved_payload = render_values(resolution.case)
    resolved_payload["units_discarded"] = list(resolution.units_discarded)
    resolved_text = f"lookback {resolution.case.case_id}: {resolution.case.status}"
    emit(args, resolved_payload, resolved_text, out)
    return 0


def antibodies_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = donor_antibodies(store, args.donor_id)
    antibody_lines = [f"{a.specificity}	identified {a.identified_on.isoformat()}" for a in found]
    entries = [
        {
            "specificity": a.specificity,
            "identified_on": a.identified_on.isoformat(),
            "notes": a.notes,
        }
        for a in found
    ]
    antibodies_payload: dict[str, object] = {
        "donor_id": args.donor_id,
        "count": len(found),
        "antibodies": entries,
    }
    antibodies_text = "\n".join(antibody_lines) or f"no identified antibodies for {args.donor_id}"
    emit(args, antibodies_payload, antibodies_text, out)
    return 0


def summary_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = testing_summary(
        store,
        performed_from=parse_datetime(args.from_at, "from") if args.from_at else None,
        performed_to=parse_datetime(args.to_at, "to") if args.to_at else None,
    )
    summary_lines = [f"total results: {summary.total_results}"]
    summary_lines.extend(
        f"{r.test_code.value}	{r.stage}	{r.result}	{r.count}" for r in summary.results
    )
    summary_lines.extend(
        f"confirmed positive {m.test_code.value}: {m.donations} donation(s)"
        for m in summary.confirmed_positives
    )
    summary_lines.append(f"open lookbacks: {summary.open_lookbacks}")
    summary_payload: dict[str, object] = {
        "total_results": summary.total_results,
        "results": [
            {"test_code": r.test_code.value, "stage": r.stage, "result": r.result, "count": r.count}
            for r in summary.results
        ],
        "confirmed_positives": [
            {"test_code": m.test_code.value, "donations": m.donations}
            for m in summary.confirmed_positives
        ],
        "lookbacks": [
            {"status": lb.status, "test_code": lb.test_code.value, "count": lb.count}
            for lb in summary.lookbacks
        ],
        "open_lookbacks": summary.open_lookbacks,
    }
    emit(args, summary_payload, "\n".join(summary_lines), out)
    return 0
