"""Lookback, antibody, and summary handlers for the test command."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.cli.common import emit, iso_or_none
from veinline.lookback_store import LookbackCase, LookbackStore
from veinline.testing_reports import donor_antibodies, testing_summary
from veinline.timeutil import parse_datetime

if TYPE_CHECKING:
    from veinline.store import Store


def payload_fields(**fields: object) -> dict[str, object]:
    """Build a JSON payload; keyword form keeps call sites compact."""
    return fields


def case_payload(case: LookbackCase) -> dict[str, object]:
    return payload_fields(
        case_id=case.case_id,
        donor_id=case.donor_id,
        trigger_donation_id=case.trigger_donation_id,
        prior_donation_id=case.prior_donation_id,
        prior_donation_status=case.prior_donation_status,
        prior_collected_at=case.prior_collected_at.isoformat(),
        test_code=case.test_code.value,
        status=case.status,
        priority=case.priority,
        created_at=case.created_at.isoformat(),
        resolved_at=iso_or_none(case.resolved_at),
        resolution_notes=case.resolution_notes,
    )


def lookback_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    lookbacks = LookbackStore(store)
    if args.lookback_command == "list":
        cases = lookbacks.list_cases(
            status=args.status, donor_id=args.donor, limit=args.limit, offset=args.offset
        )
        case_lines = [
            f"{c.case_id}\t{c.status}\t{c.priority}\t{c.test_code.value}\t"
            f"prior={c.prior_donation_id} ({c.prior_donation_status})"
            for c in cases
        ] or ["no lookback cases"]
        payload = payload_fields(cases=[case_payload(c) for c in cases], count=len(cases))
        emit(args, payload, text="\n".join(case_lines), out=out)
        return 0
    resolution = lookbacks.resolve_case(
        args.case_id,
        outcome=args.outcome,
        actor=args.actor,
        notes=args.notes,
        resolved_at=parse_datetime(args.at, "at") if args.at else None,
    )
    payload = case_payload(resolution.case)
    payload["units_discarded"] = list(resolution.units_discarded)
    emit(
        args, payload, text=f"lookback {resolution.case.case_id}: {resolution.case.status}", out=out
    )
    return 0


def antibodies_command(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    found = donor_antibodies(store, args.donor_id)
    antibody_lines = [f"{a.specificity}	identified {a.identified_on.isoformat()}" for a in found]
    entries = [
        payload_fields(
            specificity=a.specificity, identified_on=a.identified_on.isoformat(), notes=a.notes
        )
        for a in found
    ]
    payload = payload_fields(donor_id=args.donor_id, count=len(found), antibodies=entries)
    text = "\n".join(antibody_lines) or f"no identified antibodies for {args.donor_id}"
    emit(args, payload, text=text, out=out)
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
    payload = payload_fields(
        total_results=summary.total_results,
        results=[
            payload_fields(
                test_code=r.test_code.value, stage=r.stage, result=r.result, count=r.count
            )
            for r in summary.results
        ],
        confirmed_positives=[
            payload_fields(test_code=m.test_code.value, donations=m.donations)
            for m in summary.confirmed_positives
        ],
        lookbacks=[
            payload_fields(status=lb.status, test_code=lb.test_code.value, count=lb.count)
            for lb in summary.lookbacks
        ],
        open_lookbacks=summary.open_lookbacks,
    )
    emit(args, payload, text="\n".join(summary_lines), out=out)
    return 0
