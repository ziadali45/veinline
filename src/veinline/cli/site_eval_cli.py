"""Donor session site evaluation commands: evaluate, rank, summary.

``evaluate`` records one site's venue measures, yield history, spend,
and thresholds as an audited mutation and answers with exact scores,
cost per donation, and the keep/relocate/drop recommendation (plus
an adopt/extend/reject verdict for trial sites). ``rank`` and
``summary`` are reads over each site's latest evaluation. Every
command exits 1 while a drop recommendation stands in what it
reports, with the full payload printed either way; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli import common as cli
from veinline.records import render_values
from veinline.site_eval import (
    DIMENSION_WEIGHTS,
    RankedSite,
    SiteAssessment,
    SiteEvaluation,
    SiteKind,
    VenueMeasures,
)
from veinline.site_eval_store import SiteEvalStore
from veinline.store import Store

_fraction = cli.decimal_fraction_payload


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "site-eval", "donor session site evaluation")
    evaluate = commands.add_parser(
        "evaluate", help="record a site evaluation; exit 1 if drop recommended")
    evaluate.add_argument("--id", required=True, help="unique evaluation identifier")
    evaluate.add_argument("--site-id", required=True)
    evaluate.add_argument("--site-name", required=True)
    evaluate.add_argument("--kind", default="established",
                          help="established or trial (default established)")
    for flag in ("access-minutes", "space-sqm", "required-space-sqm",
                 "available-power-kw", "required-power-kw", "parking-spaces",
                 "required-parking-spaces", "catchment-population",
                 "target-catchment-population", "donation-stations",
                 "sessions-held", "attendees", "donations", "usable-units",
                 "total-cost-minor", "target-donations-per-session",
                 "max-cost-per-donation-minor"):
        evaluate.add_argument(f"--{flag}", type=int, required=True)
    evaluate.add_argument("--target-access-minutes", type=int, default=30,
                          help="median donor travel target (default 30)")
    evaluate.add_argument("--backup-power", action=argparse.BooleanOptionalAction,
                          default=False,
                          help="generator/UPS able to carry the session")
    evaluate.add_argument("--sessions-per-year", type=int, default=48)
    evaluate.add_argument("--min-overall-score", default="3/5",
                          help="keep floor, exact fraction (default 3/5)")
    cli.add_mutation_arguments(evaluate)
    rank = commands.add_parser(
        "rank", help="rank sites by latest evaluation; exit 1 if any drop")
    rank.add_argument("--kind", default=None, help="only established or trial")
    cli.add_page_arguments(rank)
    summary = commands.add_parser(
        "summary", help="site standings; exit 1 while any drop stands")
    summary.add_argument("site_id", nargs="?", default=None,
                         help="one site's latest evaluation")
    summary.add_argument("--kind", default=None,
                         help="aggregate only established or trial sites")
    cli.add_page_arguments(summary)


def _assessment_payload(result: SiteAssessment) -> dict[str, object]:
    scores = result.scores
    return {
        "scores": {name: {"score": _fraction(scores.dimension(name)),
                          "weight": _fraction(weight)}
                   for name, weight in DIMENSION_WEIGHTS},
        "overall_score": _fraction(scores.overall),
        "weakest_dimension": scores.weakest_dimension,
        "weakest_score": _fraction(scores.weakest_score),
        "attendees_per_session": _fraction(result.attendees_per_session),
        "donations_per_session": _fraction(result.donations_per_session),
        "usable_per_session": _fraction(result.usable_per_session),
        "conversion_rate": _fraction(result.conversion_rate),
        "usable_rate": _fraction(result.usable_rate),
        "usable_per_attendee": _fraction(result.usable_per_attendee),
        "yield_vs_target": _fraction(result.yield_vs_target),
        "cost_per_attendee_minor": _fraction(result.cost_per_attendee_minor),
        "cost_per_donation_minor": _fraction(result.cost_per_donation_minor),
        "cost_per_usable_minor": _fraction(result.cost_per_usable_minor),
        "cost_per_session_minor": _fraction(result.cost_per_session_minor),
        "cost_vs_ceiling": _fraction(result.cost_vs_ceiling),
        "projected_donations_per_year": _fraction(
            result.projected_donations_per_year),
        "projected_usable_per_year": _fraction(result.projected_usable_per_year),
        "projected_cost_per_year_minor": _fraction(
            result.projected_cost_per_year_minor),
        "catchment_penetration": _fraction(result.catchment_penetration),
        "donations_per_1000_catchment": _fraction(
            result.donations_per_1000_catchment),
        "space_per_station_sqm": _fraction(result.space_per_station_sqm),
        "parking_per_station": _fraction(result.parking_per_station),
        "access_excess_minutes": result.access_excess_minutes,
        "space_headroom_sqm": result.space_headroom_sqm,
        "power_headroom_kw": result.power_headroom_kw,
        "parking_headroom_spaces": result.parking_headroom_spaces,
        "catchment_gap_population": result.catchment_gap_population,
        "recommendation": result.recommendation.value,
        "drop_recommended": result.drop_recommended,
        "drop_reasons": list(result.drop_reasons),
        "relocate_reasons": list(result.relocate_reasons),
        "reason_codes": list(result.reason_codes),
        "trial_verdict": result.trial_verdict,
    }


def _site_payload(result: SiteAssessment) -> dict[str, object]:
    evaluation = result.evaluation
    return {"evaluation": render_values(
                evaluation, measures=render_values(evaluation.measures),
                min_overall_score=_fraction(evaluation.min_overall_score)),
            "assessment": _assessment_payload(result)}


def _site_text(result: SiteAssessment) -> str:
    evaluation, scores = result.evaluation, result.scores
    return (f"{evaluation.evaluation_id}\t{evaluation.site_id}"
            f"\t{evaluation.site_name}\t{evaluation.kind.value}"
            f"\tscore {scores.overall}\tweakest {scores.weakest_dimension}"
            f" {scores.weakest_score}"
            f"\tdonations/session {result.donations_per_session}"
            f"\tcost/donation {result.cost_per_donation_minor} minor"
            f"\trecommendation {result.recommendation.value}"
            f"\treasons {','.join(result.reason_codes) or '-'}"
            f"\ttrial {result.trial_verdict or '-'}")


def _emit_site(args: argparse.Namespace, result: SiteAssessment,
               out: TextIO) -> int:
    """Print one site payload; exit 1 while drop is recommended."""
    cli.emit(args, _site_payload(result), _site_text(result), out)
    return 1 if result.drop_recommended else 0


def _evaluate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    evaluation = SiteEvaluation(
        evaluation_id=args.id, site_id=args.site_id, site_name=args.site_name,
        kind=SiteKind.parse(args.kind),
        measures=VenueMeasures(
            access_minutes=args.access_minutes,
            target_access_minutes=args.target_access_minutes,
            space_sqm=args.space_sqm, required_space_sqm=args.required_space_sqm,
            available_power_kw=args.available_power_kw,
            required_power_kw=args.required_power_kw,
            backup_power=args.backup_power,
            parking_spaces=args.parking_spaces,
            required_parking_spaces=args.required_parking_spaces,
            catchment_population=args.catchment_population,
            target_catchment_population=args.target_catchment_population,
            donation_stations=args.donation_stations),
        sessions_held=args.sessions_held, attendees=args.attendees,
        donations=args.donations, usable_units=args.usable_units,
        total_cost_minor=args.total_cost_minor,
        sessions_per_year=args.sessions_per_year,
        target_donations_per_session=args.target_donations_per_session,
        max_cost_per_donation_minor=args.max_cost_per_donation_minor,
        min_overall_score=cli.exact_fraction(args.min_overall_score,
                                             "min_overall_score"),
        recorded_at=at, actor=args.actor, notes=args.notes)
    result = SiteEvalStore(store).evaluate(evaluation, at=at, actor=args.actor)
    return _emit_site(args, result, out)


def _ranked_payload(ranked: tuple[RankedSite, ...]) -> list[dict[str, object]]:
    return [{"rank": item.rank,
             "score_gap_to_leader": _fraction(item.score_gap_to_leader),
             **_site_payload(item.assessment)} for item in ranked]


def _ranked_lines(ranked: tuple[RankedSite, ...]) -> list[str]:
    return [f"#{item.rank}\t{_site_text(item.assessment)}"
            f"\tgap {item.score_gap_to_leader}" for item in ranked]


def _rank(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    ranked = SiteEvalStore(store).ranking(
        kind=cli.parse_or_none(SiteKind, args.kind), **cli.page_kwargs(args))
    drop_sites = [item.assessment.evaluation.site_id for item in ranked
                  if item.assessment.drop_recommended]
    payload: dict[str, object] = {"sites": _ranked_payload(ranked),
                                  "count": len(ranked),
                                  "drop_sites": drop_sites}
    lines = [f"ranked sites {len(ranked)}\tdrop {','.join(drop_sites) or '-'}",
             *_ranked_lines(ranked)]
    cli.emit(args, payload,
             "\n".join(lines) if ranked else "no site evaluations", out)
    return 1 if drop_sites else 0


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    sites = SiteEvalStore(store)
    if args.site_id:
        return _emit_site(args, sites.latest_for_site(args.site_id), out)
    summary = sites.summary(kind=cli.parse_or_none(SiteKind, args.kind),
                            **cli.page_kwargs(args))
    payload: dict[str, object] = {
        "sites": _ranked_payload(summary.ranked), "count": len(summary.ranked),
        "keep_sites": summary.keep_sites, "relocate_sites": summary.relocate_sites,
        "drop_sites": list(summary.drop_sites), "trial_sites": summary.trial_sites,
        "total_sessions": summary.total_sessions,
        "total_attendees": summary.total_attendees,
        "total_donations": summary.total_donations,
        "total_usable_units": summary.total_usable_units,
        "total_cost_minor": summary.total_cost_minor,
        "cost_per_donation_minor": _fraction(summary.cost_per_donation_minor),
        "cost_per_usable_minor": _fraction(summary.cost_per_usable_minor),
        "mean_overall_score": _fraction(summary.mean_overall_score),
        "best_site": summary.best_site, "worst_site": summary.worst_site,
        "drop_recommended": summary.drop_recommended,
    }
    header = (f"sites {len(summary.ranked)}\tkeep {summary.keep_sites}"
              f"\trelocate {summary.relocate_sites}"
              f"\tdrop {','.join(summary.drop_sites) or '-'}"
              f"\tdonations {summary.total_donations}"
              f"\tcost/donation {summary.cost_per_donation_minor} minor"
              f"\tmean score {summary.mean_overall_score}")
    lines = [header, *_ranked_lines(summary.ranked)]
    cli.emit(args, payload,
             "\n".join(lines) if summary.ranked else "no site evaluations", out)
    return 1 if summary.drop_recommended else 0


AREA = cli.DbArea("site-eval", register, cli.area_run(
    {"evaluate": _evaluate, "rank": _rank, "summary": _summary},
    "site-eval_command"))
