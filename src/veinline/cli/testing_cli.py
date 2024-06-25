"""Laboratory testing commands: record, panel, release, lookback."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import emit, log, require_store
from veinline.cli.lookback_cli import (
    antibodies_command,
    lookback_command,
    payload_fields,
    summary_command,
)
from veinline.donation_release import release_donation
from veinline.errors import ConflictError
from veinline.release_rules import ReleaseEvaluation
from veinline.test_algorithm import Interpretation
from veinline.testing import Result, Stage, TestCode
from veinline.testing_store import PanelStatus, TestingStore
from veinline.timeutil import parse_datetime, utc_now

if TYPE_CHECKING:
    from veinline.store import Store

COMMAND = "test"
NEEDS_DB = True
_DATETIME_HELP = "ISO datetime, for example 2026-12-24T09:30; naive values are read as UTC"


def _blocking_payload(evaluation: ReleaseEvaluation) -> list[dict[str, object]]:
    return [
        payload_fields(
            code=r.code, test_code=r.test_code.value if r.test_code else None, message=r.message
        )
        for r in evaluation.blocking
    ]


def _interpretation_payload(item: Interpretation) -> dict[str, object]:
    return payload_fields(
        test_code=item.test_code.value,
        category=item.test_code.category.value,
        status=item.status.value,
        next_stages=[s.value for s in item.next_stages],
        valid_results=item.valid_results,
        invalid_results=item.invalid_results,
        repeat_results=item.repeat_results,
        confirmed_group=item.confirmed_group.value if item.confirmed_group else None,
        specificity=item.specificity or None,
    )


def _panel_payload(panel: PanelStatus) -> dict[str, object]:
    donation = panel.donation
    return payload_fields(
        donation_id=donation.donation_id,
        donor_id=donation.donor_id,
        donation_type=donation.donation_type,
        donation_status=donation.status,
        blood_group=donation.blood_group.value,
        releasable=panel.evaluation.releasable,
        must_discard=panel.evaluation.must_discard,
        tests=[_interpretation_payload(item) for item in panel.interpretations],
        blocking_reasons=_blocking_payload(panel.evaluation),
    )


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    test = sub.add_parser(COMMAND, help="laboratory testing, release, and lookback")
    test_sub = test.add_subparsers(dest="test_command", required=True)
    record = test_sub.add_parser("record", help="record one test result")
    record.add_argument("donation_id")
    record.add_argument("--code", required=True, help="test code, for example hiv_nat")
    record.add_argument("--stage", required=True, help="initial, repeat, or confirmatory")
    record.add_argument(
        "--result", required=True, help="negative, reactive, indeterminate, invalid"
    )
    record.add_argument("--performed-at", default=None, help=_DATETIME_HELP)
    record.add_argument("--confirmed-group", default=None, help="laboratory group, for example O-")
    record.add_argument("--detail", default="", help="antibody specificity on identification")
    record.add_argument("--notes", default="")
    panel = test_sub.add_parser("panel", help="show panel status and release blocking reasons")
    panel.add_argument("donation_id")
    release = test_sub.add_parser("release", help="release a donation whose panel is complete")
    release.add_argument("donation_id")
    release.add_argument("--at", default=None, help=_DATETIME_HELP)
    lookback = test_sub.add_parser("lookback", help="lookback cases from confirmed positives")
    lookback_sub = lookback.add_subparsers(dest="lookback_command", required=True)
    listing = lookback_sub.add_parser("list", help="list lookback cases, released priors first")
    listing.add_argument("--status", default=None, help="open, cleared, confirmed, or closed")
    listing.add_argument("--donor", default=None)
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)
    resolve = lookback_sub.add_parser("resolve", help="clear, confirm, or close a lookback case")
    resolve.add_argument("case_id")
    resolve.add_argument("--outcome", required=True, help="cleared, confirmed, or closed")
    resolve.add_argument("--notes", required=True)
    resolve.add_argument("--at", default=None, help=_DATETIME_HELP)
    antibodies = test_sub.add_parser("antibodies", help="identified antibodies for a donor")
    antibodies.add_argument("donor_id")
    summary = test_sub.add_parser("summary", help="grouped result and lookback counts")
    summary.add_argument("--from", dest="from_at", default=None, help=_DATETIME_HELP)
    summary.add_argument("--to", dest="to_at", default=None, help=_DATETIME_HELP)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    performed = (
        parse_datetime(args.performed_at, "performed-at") if args.performed_at else utc_now()
    )
    group = BloodGroup.parse(args.confirmed_group) if args.confirmed_group else None
    outcome = TestingStore(store).record_result(
        args.donation_id,
        TestCode.parse(args.code),
        Stage.parse(args.stage),
        Result.parse(args.result),
        actor=args.actor,
        performed_at=performed,
        confirmed_group=group,
        detail=args.detail,
        notes=args.notes,
    )
    item = outcome.interpretation
    payload: dict[str, object] = payload_fields(
        result_id=outcome.result_id,
        donation_id=args.donation_id,
        donation_status=outcome.donation_status,
        interpretation=_interpretation_payload(item),
        units_discarded=list(outcome.units_discarded),
        lookback_case_ids=list(outcome.lookback_case_ids),
        donor_permanently_deferred=outcome.donor_permanently_deferred,
        antibody_specificity=outcome.antibody_specificity or None,
        antibody_recorded=outcome.antibody_recorded,
    )
    log.info("test.result_recorded", donation_id=args.donation_id, test_code=item.test_code.value)
    text = (
        f"{args.donation_id} {item.test_code.value}: {item.status.value} "
        f"(donation {outcome.donation_status})"
    )
    emit(args, payload, text=text, out=out)
    return 0


def _panel(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    panel = TestingStore(store).panel_status(args.donation_id)
    lines = [
        f"{panel.donation.donation_id} {panel.donation.status} "
        f"group {panel.donation.blood_group.value} "
        f"releasable={str(panel.evaluation.releasable).lower()}"
    ]
    lines.extend(f"{i.test_code.value}\t{i.status.value}" for i in panel.interpretations)
    lines.extend(
        f"blocked {r.code} {r.test_code.value if r.test_code else '-'}: {r.message}"
        for r in panel.evaluation.blocking
    )
    emit(args, _panel_payload(panel), text="\n".join(lines), out=out)
    return 0 if panel.evaluation.releasable else 1


def _release(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    try:
        outcome = release_donation(
            store,
            args.donation_id,
            actor=args.actor,
            released_at=parse_datetime(args.at, "at") if args.at else None,
        )
    except ConflictError as exc:
        if exc.code != "release_blocked":
            raise
        panel = TestingStore(store).panel_status(args.donation_id)
        payload = _panel_payload(panel)
        payload["released"] = False
        reasons = ", ".join(
            f"{r.code}:{r.test_code.value if r.test_code else '-'}"
            for r in panel.evaluation.blocking
        )
        emit(args, payload, text=f"{args.donation_id} cannot be released: {reasons}", out=out)
        return 1
    payload = payload_fields(
        donation_id=outcome.donation_id,
        released=True,
        units_released=list(outcome.units_released),
        units_held_expired=list(outcome.units_held_expired),
        blocking_reasons=[],
    )
    units_text = ", ".join(outcome.units_released) or "none"
    text = f"released {outcome.donation_id}; units available: {units_text}"
    emit(args, payload, text=text, out=out)
    return 0


def run(args: argparse.Namespace, store_or_none: Store | None, out: TextIO) -> int:
    store = require_store(store_or_none)
    handler = {
        "record": _record,
        "panel": _panel,
        "release": _release,
        "lookback": lookback_command,
        "antibodies": antibodies_command,
        "summary": summary_command,
    }[args.test_command]
    return handler(args, store, out)
