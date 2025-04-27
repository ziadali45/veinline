"""Ferritin commands: record, history, and status.

Exit 1 carries the payload whenever the answer is deficient or
at-risk, so scripts can branch on the code and still read why;
unusable input exits 2 as everywhere else.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import ferritin as fe
from veinline.cli import common as cli
from veinline.donors import Sex
from veinline.ferritin_store import DonorIronSummary, FerritinStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now


def _result_payload(result: fe.FerritinResult, sex: Sex) -> dict[str, object]:
    payload = render_values(result)
    payload["ferritin_ng_ml"] = cli.fraction_payload(result.ferritin_ng_ml, decimal=True)
    payload["status"] = result.status(sex).value
    return payload


def _result_line(result: fe.FerritinResult, sex: Sex) -> str:
    return (f"{result.result_id}\t{result.donor_id}\t{result.assayed_on.isoformat()}"
            f"\t{result.ferritin_ng_ml} ng/mL\t{result.status(sex).value}\t{result.assay}")


def _trend_payload(trend: fe.FerritinTrend | None) -> dict[str, object] | None:
    if trend is None:
        return None
    payload = render_values(trend)
    payload["slope_per_day"] = cli.fraction_payload(trend.slope_per_day, decimal=True)
    payload["slope_per_30_days"] = cli.fraction_payload(trend.slope_per_30_days, decimal=True)
    payload["days_to_deficient"] = cli.fraction_payload(trend.days_to_deficient, decimal=True)
    payload["latest_ng_ml"] = cli.fraction_payload(trend.latest_ng_ml, decimal=True)
    return payload


def _summary_payload(summary: DonorIronSummary) -> dict[str, object]:
    return {
        "donor_id": summary.donor_id, "sex": summary.sex.value,
        "status": summary.status.value if summary.status else None,
        "at_risk": summary.at_risk, "risk_reasons": list(summary.risk_reasons),
        "latest": (_result_payload(summary.latest, summary.sex) if summary.latest else None),
        "result_count": summary.result_count,
        "donations_last_year": summary.donations_last_year,
        "last_donation_on": cli.iso_or_none(summary.last_donation_on),
        "interval": render_values(summary.interval) if summary.interval else None,
        "trend": _trend_payload(summary.trend),
        "deferral": render_values(summary.deferral) if summary.deferral else None,
        "supplement_plan": (render_values(summary.supplement_plan)
                            if summary.supplement_plan else None),
        "latest_advice": (render_values(summary.latest_advice)
                          if summary.latest_advice else None),
    }


def _summary_line(summary: DonorIronSummary) -> str:
    if summary.latest is None or summary.status is None:
        return f"{summary.donor_id}\tno ferritin result recorded"
    line = (f"{summary.donor_id}\t{summary.latest.ferritin_ng_ml} ng/mL"
            f"\t{summary.status.value}\t{summary.donations_last_year} donations/year")
    if summary.interval is not None:
        line += f"\tinterval {summary.interval.recommended_interval_days}d"
    if summary.at_risk:
        line += f"\tat risk: {', '.join(summary.risk_reasons)}"
    return line


def register(sub: cli.SubParsers) -> None:
    ferritin = sub.add_parser("ferritin", help="donor ferritin and iron management")
    commands = ferritin.add_subparsers(dest="ferritin_command", required=True)
    record = commands.add_parser("record", help="record an assayed ferritin result")
    record.add_argument("--id", required=True, help="unique result identifier")
    record.add_argument("--donor", required=True, help="registered donor identifier")
    record.add_argument("--ferritin", required=True, help="exact ferritin in ng/mL, e.g. 12.5")
    record.add_argument("--assayed-on", default=None, help="assay date, YYYY-MM-DD")
    record.add_argument("--assay", default="immunoassay", help="assay method or laboratory")
    cli.add_notes_argument(record)
    history = commands.add_parser("history", help="list a donor's ferritin results")
    history.add_argument("donor_id")
    cli.add_page_arguments(history)
    status = commands.add_parser("status", help="donor iron summary and recommendations")
    status.add_argument("donor_id")
    status.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")



def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    assayed_on = parse_date_or_none(args.assayed_on, "assayed-on") or utc_now().date()
    result = fe.FerritinResult(args.id, args.donor, fe.parse_ferritin(args.ferritin),
                               assayed_on, args.assay, args.actor, notes=args.notes)
    stored = FerritinStore(store).record_result(result, actor=args.actor)
    summary = FerritinStore(store).summary(stored.donor_id, on=assayed_on)
    payload = {"result": _result_payload(stored, summary.sex),
               "at_risk": stored.status(summary.sex).at_risk,
               "deferral": render_values(fe.deferral_recommendation(stored, summary.sex)),
               "supplement_plan": render_values(
                   fe.supplement_plan(stored.status(summary.sex)))}
    cli.emit(args, payload, _result_line(stored, summary.sex), out)
    return 1 if stored.status(summary.sex).at_risk else 0


def _history(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    ferritin = FerritinStore(store)
    summary = ferritin.summary(args.donor_id)
    results = ferritin.history(args.donor_id, **cli.page_kwargs(args))
    payload: dict[str, object] = {
        "donor_id": args.donor_id, "count": len(results),
        "results": [_result_payload(result, summary.sex) for result in results],
        "at_risk": summary.at_risk, "risk_reasons": list(summary.risk_reasons),
    }
    lines = [_result_line(result, summary.sex) for result in results]
    cli.emit(args, payload, "\n".join(lines) or f"no ferritin results for {args.donor_id}", out)
    return 1 if summary.at_risk else 0


def _status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = FerritinStore(store).summary(args.donor_id, on=cli.on_date(args))
    cli.emit(args, _summary_payload(summary), _summary_line(summary), out)
    return 1 if summary.at_risk or summary.latest is None else 0



AREA = cli.DbArea("ferritin", register, cli.area_run(
    {"record": _record, "history": _history, "status": _status}, "ferritin_command"))
