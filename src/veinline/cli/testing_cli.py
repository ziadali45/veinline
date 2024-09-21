"""Laboratory testing commands: record, panel, release, lookback."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import (
    DATETIME_HELP,
    DbArea,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    add_page_arguments,
    emit,
    log,
    moment_or_now,
)
from veinline.cli.lookback_cli import (
    antibodies_command,
    lookback_command,
    summary_command,
)
from veinline.donation_release import release_donation
from veinline.errors import ConflictError
from veinline.release_rules import ReleaseEvaluation
from veinline.test_algorithm import Interpretation
from veinline.testing import Result, Stage, TestCode
from veinline.testing_store import PanelStatus, TestingStore
from veinline.timeutil import parse_datetime

if TYPE_CHECKING:
    from veinline.store import Store


def _blocking_payload(evaluation: ReleaseEvaluation) -> list[dict[str, object]]:
    return [
        {
            "code": r.code,
            "test_code": r.test_code.value if r.test_code else None,
            "message": r.message,
        }
        for r in evaluation.blocking
    ]


def _interpretation_payload(item: Interpretation) -> dict[str, object]:
    return {
        "test_code": item.test_code.value,
        "category": item.test_code.category.value,
        "status": item.status.value,
        "next_stages": [s.value for s in item.next_stages],
        "valid_results": item.valid_results,
        "invalid_results": item.invalid_results,
        "repeat_results": item.repeat_results,
        "confirmed_group": item.confirmed_group.value if item.confirmed_group else None,
        "specificity": item.specificity or None,
    }


def _panel_payload(panel: PanelStatus) -> dict[str, object]:
    donation = panel.donation
    return {
        "donation_id": donation.donation_id,
        "donor_id": donation.donor_id,
        "donation_type": donation.donation_type,
        "donation_status": donation.status,
        "blood_group": donation.blood_group.value,
        "releasable": panel.evaluation.releasable,
        "must_discard": panel.evaluation.must_discard,
        "tests": [_interpretation_payload(item) for item in panel.interpretations],
        "blocking_reasons": _blocking_payload(panel.evaluation),
    }


def register(sub: SubParsers) -> None:
    test = sub.add_parser("test", help="laboratory testing, release, and lookback")
    test_sub = test.add_subparsers(dest="test_command", required=True)
    test_record = test_sub.add_parser("record", help="record one test result")
    test_record.add_argument("donation_id")
    test_record.add_argument("--code", required=True, help="test code, for example hiv_nat")
    test_record.add_argument("--stage", required=True, help="initial, repeat, or confirmatory")
    result_help = "negative, reactive, indeterminate, invalid"
    test_record.add_argument("--result", required=True, help=result_help)
    test_record.add_argument("--performed-at", default=None, help=DATETIME_HELP)
    group_help = "laboratory group, for example O-"
    test_record.add_argument("--confirmed-group", default=None, help=group_help)
    detail_help = "antibody specificity on identification"
    test_record.add_argument("--detail", default="", help=detail_help)
    add_notes_argument(test_record)
    test_panel = test_sub.add_parser("panel", help="show panel status and release blocking reasons")
    test_panel.add_argument("donation_id")
    test_release = test_sub.add_parser("release", help="release a donation whose panel is complete")
    test_release.add_argument("donation_id")
    add_at_argument(test_release)
    lookback = test_sub.add_parser("lookback", help="lookback cases from confirmed positives")
    lookback_sub = lookback.add_subparsers(dest="lookback_command", required=True)
    lookback_list_help = "list lookback cases, released priors first"
    lookback_listing = lookback_sub.add_parser("list", help=lookback_list_help)
    lookback_status_help = "open, cleared, confirmed, or closed"
    lookback_listing.add_argument("--status", default=None, help=lookback_status_help)
    lookback_listing.add_argument("--donor", default=None)
    add_page_arguments(lookback_listing)
    lookback_resolve_help = "clear, confirm, or close a lookback case"
    lookback_resolve = lookback_sub.add_parser("resolve", help=lookback_resolve_help)
    lookback_resolve.add_argument("case_id")
    lookback_resolve.add_argument("--outcome", required=True, help="cleared, confirmed, or closed")
    lookback_resolve.add_argument("--notes", required=True)
    add_at_argument(lookback_resolve)
    donor_antibodies = test_sub.add_parser("antibodies", help="identified antibodies for a donor")
    donor_antibodies.add_argument("donor_id")
    testing_summary = test_sub.add_parser("summary", help="grouped result and lookback counts")
    testing_summary.add_argument("--from", dest="from_at", default=None, help=DATETIME_HELP)
    testing_summary.add_argument("--to", dest="to_at", default=None, help=DATETIME_HELP)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    group = BloodGroup.parse(args.confirmed_group) if args.confirmed_group else None
    outcome = TestingStore(store).record_result(
        args.donation_id,
        TestCode.parse(args.code),
        Stage.parse(args.stage),
        Result.parse(args.result),
        actor=args.actor,
        performed_at=moment_or_now(args.performed_at, "performed-at"),
        confirmed_group=group,
        detail=args.detail,
        notes=args.notes,
    )
    item = outcome.interpretation
    payload: dict[str, object] = {
        "result_id": outcome.result_id,
        "donation_id": args.donation_id,
        "donation_status": outcome.donation_status,
        "interpretation": _interpretation_payload(item),
        "units_discarded": list(outcome.units_discarded),
        "lookback_case_ids": list(outcome.lookback_case_ids),
        "donor_permanently_deferred": outcome.donor_permanently_deferred,
        "antibody_specificity": outcome.antibody_specificity or None,
        "antibody_recorded": outcome.antibody_recorded,
    }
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
    payload = {
        "donation_id": outcome.donation_id,
        "released": True,
        "units_released": list(outcome.units_released),
        "units_held_expired": list(outcome.units_held_expired),
        "blocking_reasons": [],
    }
    units_text = ", ".join(outcome.units_released) or "none"
    text = f"released {outcome.donation_id}; units available: {units_text}"
    emit(args, payload, text=text, out=out)
    return 0


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    handler = {
        "record": _record,
        "panel": _panel,
        "release": _release,
        "lookback": lookback_command,
        "antibodies": antibodies_command,
        "summary": summary_command,
    }[args.test_command]
    return handler(args, store, out)


AREA = DbArea("test", register, run)
