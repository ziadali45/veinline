"""Remote blood fridge commands: issue, stock, summary.

``issue`` records one electronic issue together with the fridge
stock snapshot it was judged against, as an audited mutation, and
answers with par standing, excursion verdict, allocation,
eligibility, replenishment, and wastage -- all exact. ``stock`` and
``summary`` are reads over each fridge's latest snapshot. Every
command exits 1 while a below-par, excursion, or quarantine standing
(or, for ``issue``, an ineligible verdict) is in what it reports,
with the full payload printed either way; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.records import render_values
from veinline.remote_issue import (
    DEFAULT_PAR,
    STOCKED_GROUPS,
    FridgeStock,
    RemoteIssue,
    RemoteIssueAssessment,
)
from veinline.remote_issue_store import RemoteIssueStore
from veinline.store import Store

_fraction = cli.decimal_fraction_payload
_GROUP_FLAGS = {BloodGroup.O_NEG: "o-neg", BloodGroup.O_POS: "o-pos",
                BloodGroup.A_NEG: "a-neg", BloodGroup.A_POS: "a-pos"}


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "remote-issue", "remote blood fridge issue")
    issue = commands.add_parser(
        "issue", help="record an electronic issue against a stock snapshot")
    issue.add_argument("--id", required=True, help="unique issue identifier")
    issue.add_argument("--stock-id", default=None,
                       help="stock snapshot identifier (default: <id>-STOCK)")
    issue.add_argument("--fridge-id", required=True)
    issue.add_argument("--site-name", required=True)
    cli.add_component_type_argument(issue, default="red_cells")
    issue.add_argument("--patient-ref", required=True,
                       help="hospital patient reference, never a name")
    issue.add_argument("--patient-group", required=True, help="for example A+")
    issue.add_argument("--units-requested", type=int, default=1)
    for group in STOCKED_GROUPS:
        flag = _GROUP_FLAGS[group]
        issue.add_argument(f"--{flag}-on-hand", type=int, default=DEFAULT_PAR[group],
                           help=f"{group.value} units on hand")
        issue.add_argument(f"--{flag}-par", type=int, default=DEFAULT_PAR[group],
                           help=f"{group.value} par level")
    for flag, default in (("expiring-within-48h", 0), ("units-received", 0),
                          ("expired-wasted", 0), ("temperature-wasted", 0),
                          ("damaged-wasted", 0), ("minutes-out-of-band", 0),
                          ("longest-excursion-minutes", 0),
                          ("readings-expected", 48), ("readings-recorded", 48)):
        issue.add_argument(f"--{flag}", type=int, default=default)
    for flag_text, default_text in (("current-temperature", "4"),
                                    ("min-temperature", "3"),
                                    ("max-temperature", "5"),
                                    ("expected-daily-use", "1")):
        issue.add_argument(f"--{flag_text}", default=default_text,
                           help="exact fraction or decimal")
    issue.add_argument("--sample-age-minutes", type=int, required=True,
                       help="age of the patient sample; must be under 4320")
    issue.add_argument("--shortest-unit-expiry-hours", type=int, required=True,
                       help="shelf life left on the shortest-dated unit")
    for flag, help_text in (
            ("antibody-screen-negative", "current antibody screen is negative"),
            ("patient-group-confirmed", "two concordant group determinations"),
            ("historical-antibody", "a historical antibody is on record"),
            ("emergency-override", "spend O- on an Rh-positive patient"),
            ("alarm-acknowledged", "excursion alarm was acknowledged")):
        issue.add_argument(f"--{flag}", action=argparse.BooleanOptionalAction,
                           default=False, help=help_text)
    cli.add_mutation_arguments(issue)
    stock = commands.add_parser(
        "stock", help="latest fridge standing; exit 1 if below par or excursion")
    stock.add_argument("fridge_id", nargs="?", default=None,
                       help="one fridge's latest snapshot")
    cli.add_page_arguments(stock)
    summary = commands.add_parser(
        "summary", help="fridge standings and issue totals; exit 1 on alert")
    cli.add_page_arguments(summary)


def _fridge_alert(result: RemoteIssueAssessment) -> bool:
    return result.par.below_par or result.temperature.excursion \
        or result.temperature.quarantine


def _payload(result: RemoteIssueAssessment) -> dict[str, object]:
    stock, par, temperature = result.stock, result.par, result.temperature
    wastage, allocation, replenishment = (result.wastage, result.allocation,
                                          result.replenishment)
    return {
        "stock": render_values(
            stock, current_temperature_celsius=_fraction(
                stock.current_temperature_celsius),
            min_temperature_celsius=_fraction(stock.min_temperature_celsius),
            max_temperature_celsius=_fraction(stock.max_temperature_celsius),
            expected_daily_use=_fraction(stock.expected_daily_use)),
        "issue": render_values(result.issue),
        "par": {
            "groups": [{"group": item.group.value, "on_hand": item.on_hand,
                        "par": item.par, "shortfall": item.shortfall,
                        "surplus": item.surplus,
                        "fill_rate": _fraction(item.fill_rate),
                        "below_par": item.below_par, "empty": item.empty}
                       for item in par.groups],
            "total_on_hand": par.total_on_hand, "total_par": par.total_par,
            "fill_rate": _fraction(par.fill_rate), "shortfall": par.shortfall,
            "surplus": par.surplus,
            "below_par_groups": [group.value for group in par.below_par_groups],
            "empty_groups": [group.value for group in par.empty_groups],
            "status": par.status.value, "below_par": par.below_par},
        "temperature": {
            "band_low_celsius": _fraction(temperature.band_low_celsius),
            "band_high_celsius": _fraction(temperature.band_high_celsius),
            "excursion": temperature.excursion, "direction": temperature.direction,
            "max_deviation_celsius": _fraction(temperature.max_deviation_celsius),
            "current_out_of_band": temperature.current_out_of_band,
            "minutes_out_of_band": stock.minutes_out_of_band,
            "longest_excursion_minutes": stock.longest_excursion_minutes,
            "readings_expected": stock.readings_expected,
            "readings_recorded": stock.readings_recorded,
            "monitoring_completeness": _fraction(
                temperature.monitoring_completeness),
            "monitoring_gap": temperature.monitoring_gap,
            "alarm_acknowledged": stock.alarm_acknowledged,
            "quarantine": temperature.quarantine,
            "reason_codes": list(temperature.reason_codes)},
        "wastage": {
            "units_received": stock.units_received,
            "expired_wasted": stock.expired_wasted,
            "temperature_wasted": stock.temperature_wasted,
            "damaged_wasted": stock.damaged_wasted, "wasted": wastage.wasted,
            "wastage_rate": _fraction(wastage.wastage_rate),
            "expired_share": _fraction(wastage.expired_share),
            "temperature_share": _fraction(wastage.temperature_share),
            "damaged_share": _fraction(wastage.damaged_share),
            "above_threshold": wastage.above_threshold},
        "allocation": {
            "lines": [{"group": line.group.value, "units": line.units}
                      for line in allocation.lines],
            "requested": allocation.requested, "allocated": allocation.allocated,
            "shortfall": allocation.shortfall, "complete": allocation.complete,
            "exact_units": allocation.exact_units,
            "substitute_units": allocation.substitute_units,
            "o_neg_units": allocation.o_neg_units,
            "o_neg_reserved_units": allocation.o_neg_reserved_units},
        "replenishment": {
            "lines": [{"group": line.group.value, "remaining": line.remaining,
                       "order_units": line.order_units}
                      for line in replenishment.lines],
            "total_remaining": replenishment.total_remaining,
            "total_order_units": replenishment.total_order_units,
            "fill_rate_after": _fraction(replenishment.fill_rate_after),
            "days_of_cover_before": _fraction(replenishment.days_of_cover_before),
            "days_of_cover_after": _fraction(replenishment.days_of_cover_after),
            "urgency": replenishment.urgency.value,
            "due_within_hours": replenishment.urgency.due_within_hours,
            "reason_codes": list(replenishment.reason_codes)},
        "eligible": result.eligible, "reason_codes": list(result.reason_codes),
        "alert": result.alert, "fridge_alert": _fridge_alert(result),
    }


def _text(result: RemoteIssueAssessment) -> str:
    stock, par = result.stock, result.par
    allocation = ",".join(f"{line.group.value}x{line.units}"
                          for line in result.allocation.lines) or "-"
    return (f"{result.issue.issue_id}\t{stock.fridge_id}\t{stock.site_name}"
            f"\t{result.issue.patient_ref} {result.issue.patient_group.value}"
            f"\tpar {par.status.value} {par.total_on_hand}/{par.total_par}"
            f" fill {par.fill_rate}"
            f"\texcursion {result.temperature.excursion}"
            f" quarantine {result.temperature.quarantine}"
            f"\tallocation {allocation}"
            f"\teligible {result.eligible}"
            f" reasons {','.join(result.reason_codes) or '-'}"
            f"\treplenish {result.replenishment.total_order_units}"
            f" {result.replenishment.urgency.value}"
            f"\twastage {result.wastage.wastage_rate}")


def _issue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    stock_id = args.stock_id or f"{args.id}-STOCK"
    counts = {f"{flag.replace('-', '_')}_{kind}": getattr(
        args, f"{flag.replace('-', '_')}_{kind}")
        for flag in _GROUP_FLAGS.values() for kind in ("on_hand", "par")}
    stock = FridgeStock(
        stock_id=stock_id, fridge_id=args.fridge_id, site_name=args.site_name,
        component_type=ComponentType.parse(args.component_type), **counts,
        expiring_within_48h=args.expiring_within_48h,
        units_received=args.units_received, expired_wasted=args.expired_wasted,
        temperature_wasted=args.temperature_wasted,
        damaged_wasted=args.damaged_wasted,
        current_temperature_celsius=cli.exact_fraction(
            args.current_temperature, "current_temperature"),
        min_temperature_celsius=cli.exact_fraction(
            args.min_temperature, "min_temperature"),
        max_temperature_celsius=cli.exact_fraction(
            args.max_temperature, "max_temperature"),
        minutes_out_of_band=args.minutes_out_of_band,
        longest_excursion_minutes=args.longest_excursion_minutes,
        readings_expected=args.readings_expected,
        readings_recorded=args.readings_recorded,
        alarm_acknowledged=args.alarm_acknowledged,
        expected_daily_use=cli.exact_fraction(
            args.expected_daily_use, "expected_daily_use"),
        recorded_at=at, recorded_by=args.actor)
    issue = RemoteIssue(
        issue_id=args.id, stock_id=stock_id, patient_ref=args.patient_ref,
        patient_group=BloodGroup.parse(args.patient_group),
        units_requested=args.units_requested,
        antibody_screen_negative=args.antibody_screen_negative,
        patient_group_confirmed=args.patient_group_confirmed,
        historical_antibody=args.historical_antibody,
        sample_age_minutes=args.sample_age_minutes,
        shortest_unit_expiry_hours=args.shortest_unit_expiry_hours,
        emergency_override=args.emergency_override, issued_at=at,
        actor=args.actor, notes=args.notes)
    result = RemoteIssueStore(store).record_issue(stock, issue, at=at,
                                                  actor=args.actor)
    cli.emit(args, _payload(result), _text(result), out)
    return 1 if result.alert else 0


def _stock(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    remote = RemoteIssueStore(store)
    fridges = (remote.latest_for_fridge(args.fridge_id),) if args.fridge_id \
        else remote.latest_per_fridge(**cli.page_kwargs(args))
    payload = {"fridges": [_payload(item) for item in fridges],
               "count": len(fridges),
               "alert_fridges": [item.stock.fridge_id for item in fridges
                                 if _fridge_alert(item)]}
    lines = [_text(item) for item in fridges]
    return cli.emit_verdict(args, payload, "\n".join(lines) or "no remote fridges", out,
                            ok=not (payload["alert_fridges"]))


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = RemoteIssueStore(store).summary(**cli.page_kwargs(args))
    payload: dict[str, object] = {
        "fridges": [_payload(item) for item in summary.fridges],
        "count": len(summary.fridges),
        "below_par_fridges": list(summary.below_par_fridges),
        "critical_fridges": list(summary.critical_fridges),
        "excursion_fridges": list(summary.excursion_fridges),
        "quarantine_fridges": list(summary.quarantine_fridges),
        "urgent_fridges": list(summary.urgent_fridges),
        "total_on_hand": summary.total_on_hand, "total_par": summary.total_par,
        "fill_rate": _fraction(summary.fill_rate),
        "total_replenishment_units": summary.total_replenishment_units,
        "units_received": summary.units_received,
        "units_wasted": summary.units_wasted,
        "wastage_rate": _fraction(summary.wastage_rate),
        "issues_total": summary.issues_total,
        "eligible_issues": summary.eligible_issues,
        "ineligible_issues": summary.ineligible_issues,
        "units_requested": summary.units_requested,
        "units_allocated": summary.units_allocated, "alert": summary.alert}
    header = (f"fridges {len(summary.fridges)}"
              f"\tbelow-par {','.join(summary.below_par_fridges) or '-'}"
              f"\texcursion {','.join(summary.excursion_fridges) or '-'}"
              f"\tquarantine {','.join(summary.quarantine_fridges) or '-'}"
              f"\tfill {summary.fill_rate}"
              f"\treplenish {summary.total_replenishment_units}"
              f"\tissues {summary.eligible_issues}/{summary.issues_total} eligible"
              f"\twastage {summary.wastage_rate}")
    lines = [header, *(_text(item) for item in summary.fridges)]
    cli.emit(args, payload, "\n".join(lines) if summary.fridges
             else "no remote fridges", out)
    return 1 if summary.alert else 0


AREA = cli.DbArea("remote-issue", register, cli.area_run(
    {"issue": _issue, "stock": _stock, "summary": _summary},
    "remote-issue_command"))
