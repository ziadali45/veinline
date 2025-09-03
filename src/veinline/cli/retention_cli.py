"""Retention commands: cohorts, at-risk, reactivate.

``cohorts`` reports exact retention curves by first-donation year
or quarter, the return rate after ended deferrals, lifecycle state
counts, and lifetime totals. ``at-risk`` lists non-retired donors
at or above a lapse-score floor, worst first, exiting 1 with the
full payload when anyone is at risk. ``reactivate`` is the audited
mutation: it records any supplied distance bands, targets lapsed
donors by the published rules, and freezes a snapshot behind each
target. Unusable input exits 2.
"""

from __future__ import annotations

import argparse
from datetime import date
from fractions import Fraction
from typing import TextIO

from veinline import retention as rt
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.records import render_values
from veinline.retention_store import RetentionStore
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _as_of(args: argparse.Namespace) -> date:
    return parse_date_or_none(args.as_of, "as_of") or utc_now().date()


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "retention", "donor retention, lapse risk, reactivation")
    cohorts = commands.add_parser(
        "cohorts", help="exact retention curves by first-donation cohort")
    cohorts.add_argument("--as-of", default=None, help="date, YYYY-MM-DD")
    cohorts.add_argument("--grain", default="quarter", help="year or quarter")
    at_risk = commands.add_parser(
        "at-risk", help="donors at/above the lapse floor; exit 1 if any")
    at_risk.add_argument("--as-of", default=None, help="date, YYYY-MM-DD")
    at_risk.add_argument("--min-score", type=int, default=rt.DEFAULT_AT_RISK_SCORE)
    cli.add_page_arguments(at_risk)
    reactivate = commands.add_parser(
        "reactivate", help="create a reactivation campaign over lapsed donors")
    reactivate.add_argument("--id", required=True, help="unique campaign identifier")
    reactivate.add_argument("--name", required=True, help="campaign name")
    reactivate.add_argument("--as-of", default=None, help="date, YYYY-MM-DD")
    reactivate.add_argument("--min-score", type=int,
                            default=rt.DEFAULT_AT_RISK_SCORE)
    reactivate.add_argument("--limit", type=int, default=100,
                            help="maximum targets (default 100)")
    reactivate.add_argument(
        "--distance", action="append", default=[], metavar="DONOR:BAND",
        help="record a donor travel band first: near, moderate, or far")
    cli.add_mutation_arguments(reactivate)


def _cohort_payload(curve: rt.CohortCurve) -> dict[str, object]:
    return render_values(
        curve, repeat_rate=_fraction(curve.repeat_rate),
        mean_donations=_fraction(curve.mean_donations),
        mean_components=_fraction(curve.mean_components),
        points=[render_values(point, rate=_fraction(point.rate))
                for point in curve.points])


def _cohorts(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    as_of = _as_of(args)
    summary = RetentionStore(store).cohort_summary(
        as_of=as_of, grain=rt.CohortGrain.parse(args.grain))
    payload: dict[str, object] = {
        "as_of": summary.as_of.isoformat(), "grain": summary.grain.value,
        "donors": summary.donors, "total_donations": summary.total_donations,
        "total_components": summary.total_components,
        "state_counts": {state.value: count
                         for state, count in summary.state_counts},
        "return_after_deferral": render_values(
            summary.returns, rate=_fraction(summary.returns.rate),
            median_days_to_return=_fraction(
                summary.returns.median_days_to_return)),
        "cohorts": [_cohort_payload(curve) for curve in summary.curves],
    }
    lines = []
    for curve in summary.curves:
        rates = " ".join(
            f"{point.horizon_days}d:"
            f"{point.rate if point.rate is not None else 'n/a'}"
            for point in curve.points)
        lines.append(f"{curve.cohort}\tdonors {curve.donors}"
                     f"\trepeat {curve.repeat_rate}\t{rates}")
    states = " ".join(f"{state.value} {count}"
                      for state, count in summary.state_counts)
    returns = summary.returns
    lines.append(f"states {states}\tdonations {summary.total_donations}"
                 f"\tcomponents {summary.total_components}")
    lines.append(f"return_after_deferral "
                 f"{returns.rate if returns.rate is not None else 'n/a'}"
                 f" ({returns.returned}/{returns.ended_deferrals})")
    return cli.emit(args, payload, "\n".join(lines), out)


def _assessment_payload(item: rt.RetentionAssessment) -> dict[str, object]:
    lifetime = item.lifetime
    return {
        "donor_id": item.donor_id, "state": item.state.value,
        "risk_score": item.risk_score, "risk_band": item.risk_band.value,
        "factors": render_values(item.factors, total=item.risk_score),
        "recency_days": item.recency_days,
        "distance_band": item.distance_band.value,
        "deferral_count": item.deferral_count,
        "reason_codes": list(item.reason_codes),
        "lifetime": render_values(
            lifetime,
            components_per_donation=_fraction(
                lifetime.components_per_donation),
            donations_per_year=_fraction(lifetime.donations_per_year),
            tier=lifetime.tier),
    }


def _assessment_line(item: rt.RetentionAssessment) -> str:
    factors = item.factors
    return (f"{item.donor_id}\t{item.state.value}\tscore {item.risk_score}"
            f" ({item.risk_band.value})\trecency {factors.recency}"
            f" frequency {factors.frequency} deferral {factors.deferral}"
            f" distance {factors.distance}\tdonations"
            f" {item.lifetime.donations}\tcomponents"
            f" {item.lifetime.components}\t{','.join(item.reason_codes)}")


def _at_risk(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = RetentionStore(store).at_risk(
        as_of=_as_of(args), min_score=args.min_score,
        limit=args.limit, offset=args.offset)
    payload: dict[str, object] = {
        "as_of": report.as_of.isoformat(), "min_score": report.min_score,
        "total_at_risk": report.total,
        "at_risk": [_assessment_payload(item) for item in report.assessments],
        "count": len(report.assessments),
    }
    lines = [_assessment_line(item) for item in report.assessments]
    cli.emit(args, payload, "\n".join(lines) or "no donors at risk", out)
    return 1 if report.total else 0


def _distances(entries: list[str]) -> dict[str, rt.DistanceBand]:
    distances: dict[str, rt.DistanceBand] = {}
    for entry in entries:
        donor_id, separator, band = entry.partition(":")
        if not separator or not donor_id.strip() or not band.strip():
            reject(f"distance {entry!r} must look like DONOR:BAND",
                   "bad_distance_entry")
        if donor_id.strip() in distances:
            reject(f"distance given twice for {donor_id.strip()}",
                   "duplicate_distance_entry")
        distances[donor_id.strip()] = rt.DistanceBand.parse(band.strip())
    return distances


def _reactivate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = RetentionStore(store).create_campaign(
        args.id, args.name, as_of=_as_of(args), actor=args.actor,
        min_score=args.min_score, limit=args.limit, at=cli.at_moment(args),
        distances=_distances(args.distance), notes=args.notes)
    campaign = result.campaign
    payload: dict[str, object] = {
        "campaign": render_values(campaign),
        "targets": [render_values(target) for target in result.targets],
        "snapshots": [render_values(snapshot, risk_band=snapshot.risk_band.value)
                      for snapshot in result.snapshots],
        "count": len(result.targets),
    }
    lines = [f"{campaign.campaign_id}\t{campaign.name}\ttargets"
             f" {campaign.target_count} as of {campaign.as_of.isoformat()}"]
    lines += [f"{target.target_rank}\t{target.donor_id}\tscore"
              f" {target.risk_score}\t{','.join(target.reason_codes)}"
              for target in result.targets]
    return cli.emit(args, payload, "\n".join(lines), out)


AREA = cli.DbArea("retention", register, cli.area_run(
    {"cohorts": _cohorts, "at-risk": _at_risk, "reactivate": _reactivate},
    "retention_command"))
