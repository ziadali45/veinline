"""Typed donor panel commands.

``coverage`` and ``summary`` print the full exact payload either
way and exit 1 while the panel is below its targets, so a chase
script can alert on the code while the shortfalls stay readable.
Unusable input is exit 2; a duplicate or unqualified enrolment is
exit 1 via the typed error codes.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import donor_panel as panel
from veinline.cli import common as cli
from veinline.donor_panel_store import DonorPanelStore
from veinline.records import render_values
from veinline.store import Store


def _targets(args: argparse.Namespace) -> panel.PanelTargets:
    return panel.validate_targets(panel.PanelTargets(
        panel_size=args.panel_size_target,
        negative_per_antigen=args.negative_target,
        typed_share=cli.percent_fraction(args.typed_share_percent, "typed_share"),
        readiness=cli.percent_fraction(args.readiness_percent, "readiness"),
        activity_share=cli.percent_fraction(args.activity_percent, "activity_share"),
        retention_share=cli.percent_fraction(args.retention_percent,
                                             "retention_share"),
        activity_window_days=args.window_days))


def _targets_payload(targets: panel.PanelTargets) -> dict[str, object]:
    return {"panel_size": targets.panel_size,
            "negative_per_antigen": targets.negative_per_antigen,
            "typed_share": cli.decimal_fraction_payload(targets.typed_share),
            "readiness": cli.decimal_fraction_payload(targets.readiness),
            "activity_share": cli.decimal_fraction_payload(targets.activity_share),
            "retention_share": cli.decimal_fraction_payload(targets.retention_share),
            "activity_window_days": targets.activity_window_days}


def _enrol(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    enrolled_on = cli.on_date(args)
    record = DonorPanelStore(store).enrol(args.donor_id, enrolled_on,
                                          actor=args.actor, notes=args.notes)
    text = (f"{record.donor_id}\tenrolled {record.enrolled_on.isoformat()}"
            f"\ttyped {record.typed_count_at_enrolment}/16"
            f"\tnegative {record.negative_count_at_enrolment}")
    return cli.emit(args, {"membership": render_values(record)}, text, out)


def _coverage_entry(row: panel.AntigenPanelCoverage) -> dict[str, object]:
    return {"antigen": row.antigen, "typed_donors": row.typed_donors,
            "negative_donors": row.negative_donors,
            "typed_share": cli.decimal_fraction_payload(row.typed_share),
            "negative_share_of_typed":
                cli.decimal_fraction_payload(row.negative_share_of_typed),
            "negative_share_of_panel":
                cli.decimal_fraction_payload(row.negative_share_of_panel),
            "negative_target": row.negative_target, "shortfall": row.shortfall,
            "recruitment_need": row.recruitment_need,
            "meets_target": row.meets_target}


def _verdict(args: argparse.Namespace, payload: dict[str, object], text: str,
             out: TextIO, *, meets: bool) -> int:
    cli.emit(args, payload, text, out)
    return 0 if meets else 1


def _coverage(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    as_of = cli.on_date(args)
    report = DonorPanelStore(store).coverage(as_of, _targets(args))
    payload: dict[str, object] = {"as_of": as_of.isoformat(),
        "panel_size": report.panel_size,
        "targets": _targets_payload(report.targets),
        "panel_shortfall": report.panel_shortfall,
        "below_target": list(report.below_target),
        "recruitment_need": report.recruitment_need,
        "meets_target": report.meets_target,
        "reason_codes": list(report.reason_codes),
        "by_antigen": [_coverage_entry(row) for row in report.by_antigen]}
    header = (f"panel {report.panel_size}/{report.targets.panel_size} donors"
              f"\tshortfall {report.panel_shortfall}"
              f"\trecruitment need {report.recruitment_need}")
    lines = [header] + [
        f"{row.antigen}\ttyped {row.typed_donors}\tnegative {row.negative_donors}"
        f"\ttarget {row.negative_target}\tshortfall {row.shortfall}"
        + ("" if row.meets_target else "\tbelow target")
        for row in report.by_antigen]
    return _verdict(args, payload, "\n".join(lines), out, meets=report.meets_target)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    as_of = cli.on_date(args)
    summary = DonorPanelStore(store).summary(as_of, _targets(args))
    readiness = summary.readiness
    payload: dict[str, object] = {"as_of": as_of.isoformat(),
        "panel_size": summary.panel_size,
        "targets": _targets_payload(summary.targets),
        "recruitable_donors": summary.recruitable_donors,
        "active_donors": summary.active_donors,
        "retained_donors": summary.retained_donors,
        "never_donated_donors": summary.never_donated_donors,
        "recent_donations": summary.recent_donations,
        "extensively_typed_donors": summary.extensively_typed_donors,
        "rare_donors": summary.rare_donors,
        "retention_rate": cli.decimal_fraction_payload(summary.retention_rate),
        "activity_rate": cli.decimal_fraction_payload(summary.activity_rate),
        "recruitable_rate": cli.decimal_fraction_payload(summary.recruitable_rate),
        "donations_per_member":
            cli.decimal_fraction_payload(summary.donations_per_member),
        "mean_typed_antigens":
            cli.decimal_fraction_payload(summary.mean_typed_antigens),
        "mean_negative_antigens":
            cli.decimal_fraction_payload(summary.mean_negative_antigens),
        "mean_days_since_last_donation":
            cli.decimal_fraction_payload(summary.mean_days_since_last_donation),
        "by_blood_group": [{"blood_group": group, "donors": count,
                            "share": cli.decimal_fraction_payload(
                                Fraction(count, summary.panel_size)
                                if summary.panel_size else None)}
                           for group, count in summary.by_blood_group],
        "below_target": list(summary.coverage.below_target),
        "recruitment_need": summary.coverage.recruitment_need,
        "readiness": {
            "score": cli.decimal_fraction_payload(readiness.score),
            "band": readiness.band, "meets_target": readiness.meets_target,
            "antigen_attainment":
                cli.decimal_fraction_payload(readiness.antigen_attainment),
            "panel_size_attainment":
                cli.decimal_fraction_payload(readiness.panel_size_attainment),
            "activity_attainment":
                cli.decimal_fraction_payload(readiness.activity_attainment),
            "retention_attainment":
                cli.decimal_fraction_payload(readiness.retention_attainment)},
        "meets_target": summary.meets_target,
        "reason_codes": list(summary.reason_codes)}
    text = (f"panel {summary.panel_size} donors\tactive {summary.active_donors}"
            f"\tretained {summary.retained_donors}"
            f"\treadiness {readiness.score} ({readiness.band})"
            + ("" if summary.meets_target
               else f"\t{', '.join(summary.reason_codes)}"))
    return _verdict(args, payload, text, out, meets=summary.meets_target)


def _add_target_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")
    parser.add_argument("--panel-size-target", type=int, default=200)
    parser.add_argument("--negative-target", type=int, default=10,
                        help="negative donors wanted per antigen")
    parser.add_argument("--typed-share-percent", default="90")
    parser.add_argument("--readiness-percent", default="80")
    parser.add_argument("--activity-percent", default="50")
    parser.add_argument("--retention-percent", default="90")
    parser.add_argument("--window-days", type=int, default=365)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "donor-panel", "typed donor panel management")
    enrol = commands.add_parser("enrol", help="enrol a typed donor on the panel")
    enrol.add_argument("donor_id")
    enrol.add_argument("--on", default=None, help="enrolment date, YYYY-MM-DD")
    cli.add_notes_argument(enrol)
    coverage = commands.add_parser("coverage", help="per-antigen panel coverage")
    _add_target_arguments(coverage)
    summary = commands.add_parser("summary", help="panel retention and readiness")
    _add_target_arguments(summary)


_HANDLERS = {"enrol": _enrol, "coverage": _coverage, "summary": _summary}

AREA = cli.DbArea("donor-panel", register, cli.area_run(_HANDLERS, "donor-panel_command"))
