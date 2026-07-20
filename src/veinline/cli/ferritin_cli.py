"""Ferritin commands: record, history, status, at-risk, trend, advise.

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
    commands = cli.command_group(sub, "ferritin", "donor ferritin and iron management")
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
    _register_reports(commands)


def _register_reports(commands: cli.SubParsers) -> None:
    """At-risk, trend, and advice commands; filled in below."""
    at_risk = commands.add_parser("at-risk", help="list donors at risk of iron depletion")
    at_risk.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    cli.add_page_arguments(at_risk)
    trend = commands.add_parser("trend", help="ferritin trend and projected depletion")
    trend.add_argument("donor_id")
    advise = commands.add_parser("advise", help="record iron supplementation advice")
    advise.add_argument("--id", required=True, help="unique advice identifier")
    advise.add_argument("--donor", required=True, help="registered donor identifier")
    advise.add_argument("--preparation", required=True,
                        help="ferrous_sulfate, ferrous_fumarate, ferrous_gluconate,"
                             " dietary_only, or none")
    advise.add_argument("--elemental-iron-mg", type=int, default=0)
    advise.add_argument("--doses-per-week", type=int, default=0)
    advise.add_argument("--duration-days", type=int, default=0)
    advise.add_argument("--advised-on", default=None, help="advice date, YYYY-MM-DD")
    advise.add_argument("--based-on", default=None, help="ferritin result identifier")
    cli.add_notes_argument(advise)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    assayed_on = parse_date_or_none(args.assayed_on, "assayed-on") or utc_now().date()
    result = fe.FerritinResult(args.id, args.donor, fe.parse_ferritin(args.ferritin),
                               assayed_on, args.assay, recorded_by=args.actor, notes=args.notes)
    stored = FerritinStore(store).record_result(result, actor=args.actor)
    summary = FerritinStore(store).summary(stored.donor_id, on=assayed_on)
    payload = {"result": _result_payload(stored, summary.sex),
               "at_risk": stored.status(summary.sex).at_risk,
               "deferral": render_values(fe.deferral_recommendation(stored, summary.sex)),
               "supplement_plan": render_values(
                   fe.supplement_plan(stored.status(summary.sex)))}
    return cli.emit_verdict(args, payload, _result_line(stored, summary.sex), out,
                            ok=not (stored.status(summary.sex).at_risk))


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
    return cli.emit_verdict(args, payload,
                            "\n".join(lines) or f"no ferritin results for {args.donor_id}", out,
                            ok=not (summary.at_risk))


def _status(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = FerritinStore(store).summary(args.donor_id, on=cli.on_date(args))
    cli.emit(args, _summary_payload(summary), _summary_line(summary), out)
    return 1 if summary.at_risk or summary.latest is None else 0


def _at_risk(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    flagged = FerritinStore(store).at_risk(on=cli.on_date(args), **cli.page_kwargs(args))
    payload: dict[str, object] = {"count": len(flagged),
                                  "donors": [_summary_payload(s) for s in flagged]}
    lines = [_summary_line(summary) for summary in flagged]
    return cli.emit_verdict(args, payload,
                            "\n".join(lines) or "no donors at risk of iron depletion", out,
                            ok=not (flagged))


def _trend(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = FerritinStore(store).summary(args.donor_id)
    payload: dict[str, object] = {"donor_id": args.donor_id,
                                  "trend": _trend_payload(summary.trend),
                                  "at_risk": summary.at_risk,
                                  "risk_reasons": list(summary.risk_reasons)}
    if summary.trend is None:
        cli.emit(args, payload, f"no ferritin results for {args.donor_id}", out)
        return 1
    trend = summary.trend
    slope = trend.slope_per_30_days
    text = (f"{args.donor_id}\t{trend.direction.value}"
            f"\tslope {slope} ng/mL/30d" if slope is not None
            else f"{args.donor_id}\t{trend.direction.value}")
    if trend.projected_depletion_on is not None:
        text += f"\tprojected depletion {trend.projected_depletion_on.isoformat()}"
    return cli.emit_verdict(args, payload, text, out, ok=not (summary.at_risk))


def _advise(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    advised_on = parse_date_or_none(args.advised_on, "advised-on") or utc_now().date()
    advice = fe.IronSupplementAdvice(
        args.id, args.donor, advised_on, fe.SupplementPreparation.parse(args.preparation),
        args.elemental_iron_mg, args.doses_per_week, args.duration_days, args.actor,
        based_on_result_id=args.based_on, notes=args.notes)
    stored = FerritinStore(store).record_advice(advice, actor=args.actor)
    text = (f"{stored.advice_id}\t{stored.donor_id}\t{stored.preparation.value}"
            f"\t{stored.elemental_iron_mg}mg x{stored.doses_per_week}/week"
            f"\t{stored.duration_days}d")
    return cli.emit_record(args, "advice", stored, text, out)


AREA = cli.DbArea("ferritin", register, cli.area_run(
    {"record": _record, "history": _history, "status": _status, "at-risk": _at_risk,
     "trend": _trend, "advise": _advise}, "ferritin_command"))
