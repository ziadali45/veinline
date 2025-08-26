"""Inventory optimisation commands: par, simulate, age.

``par`` records a policy from demand history and the shelf as
found, exiting 1 with payload below par. ``simulate`` replays and
stores a policy run, exiting 1 on stockout. ``age`` profiles shelf
freshness per cell, exiting 1 when expired units are still held.
Fractions are exact; unusable input exits 2.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import TextIO

from veinline import inventory_opt_store as opt_store
from veinline.blood import BloodGroup, ComponentType
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.inventory_opt import AgeBucket
from veinline.records import render_values
from veinline.store import Store


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _service_level(text: str) -> Fraction:
    """Parse a service-level percent exactly: ``97.5`` is 39/40."""
    try:
        percent = Decimal(text.strip())
    except InvalidOperation:
        reject(f"service level {text!r} is not a percent", "bad_service_level")
    if not percent.is_finite():
        reject(f"service level {text!r} is not a percent", "bad_service_level")
    return Fraction(percent) / 100


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "inventory-opt", "par levels, policy simulation, shelf age")
    par = commands.add_parser("par", help="record a par policy; exit 1 below par")
    par.add_argument("--id", required=True, help="unique policy identifier")
    cli.add_component_type_argument(par, required=True)
    par.add_argument("--blood-group", required=True)
    par.add_argument("--history-days", type=int, default=opt_store.DEFAULT_HISTORY_DAYS)
    par.add_argument("--lead-days", type=int, default=opt_store.DEFAULT_LEAD_DAYS)
    par.add_argument("--review-days", type=int, default=opt_store.DEFAULT_REVIEW_DAYS)
    par.add_argument("--service-level", default="95",
                     help="tabulated percent: 80, 85, 90, 95, 97.5, 99, 99.5, 99.9")
    cli.add_mutation_arguments(par)
    simulate = commands.add_parser("simulate", help="replay a policy; exit 1 on stockout")
    simulate.add_argument("policy_id")
    simulate.add_argument("--id", required=True, help="unique simulation identifier")
    simulate.add_argument("--shelf-life-days", type=int, required=True,
                          help="shelf life of arriving units, in days")
    simulate.add_argument("--opening-units", type=int, default=None)
    simulate.add_argument("--history-days", type=int, default=None)
    cli.add_mutation_arguments(simulate)
    age = commands.add_parser("age", help="shelf age/freshness; exit 1 if expired held")
    cli.add_at_argument(age)
    cli.add_component_type_argument(age)
    age.add_argument("--blood-group", default=None)


def _par_payload(result: opt_store.ParAssessment) -> dict[str, object]:
    record, policy = result.record, result.policy
    cover = result.substitution
    return {
        "policy": render_values(
            record, service_level=_fraction(record.service_level),
            mean_daily=_fraction(record.mean_daily),
            variance_daily=_fraction(record.variance_daily),
            z=_fraction(policy.z), lead_mean=_fraction(policy.lead_mean),
            lead_variance=_fraction(policy.lead_variance),
            lead_safety_stock=policy.lead_safety_stock,
            protection_mean=_fraction(policy.protection_mean),
            protection_variance=_fraction(policy.protection_variance),
            par_level=policy.par_level, peak_daily=policy.stats.peak_daily,
            shortfall_units=result.assessment.shortfall_units,
            surplus_units=result.assessment.surplus_units,
            at_or_below_reorder=result.assessment.at_or_below_reorder),
        "substitution": render_values(
            cover, exact_cover_days=_fraction(cover.exact_cover_days),
            total_cover_days=_fraction(cover.total_cover_days),
            cover_gain_days=_fraction(cover.cover_gain_days),
            substitution_share=_fraction(cover.substitution_share),
            total_usable_units=cover.total_usable_units),
    }


def _par(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = opt_store.InventoryOptStore(store).record_par(
        args.id, ComponentType.parse(args.component_type),
        BloodGroup.parse(args.blood_group), at=cli.at_moment(args),
        history_days=args.history_days, lead_days=args.lead_days,
        review_days=args.review_days, service_level=_service_level(args.service_level),
        notes=args.notes, actor=args.actor)
    record = result.record
    text = (f"{record.policy_id}\t{record.component_type.value}/{record.blood_group.value}"
            f"\tmean {record.mean_daily}/day\tpar {record.order_up_to}"
            f"\treorder {record.reorder_point}\tsafety {record.safety_stock}"
            f"\tavailable {record.available_units}"
            f"\t{'below_par' if record.below_par else 'at_or_above_par'}")
    cli.emit(args, _par_payload(result), text, out)
    return 1 if record.below_par else 0


def _simulate_payload(result: opt_store.SimulationAssessment) -> dict[str, object]:
    record, run = result.record, result.run
    return {
        "simulation": render_values(
            record, fill_rate=_fraction(record.fill_rate),
            wastage_rate=_fraction(record.wastage_rate),
            average_closing_units=_fraction(record.average_closing_units),
            stockout_rate=_fraction(run.stockout_rate),
            reorder_point=run.reorder_point, order_up_to=run.order_up_to,
            lead_days=run.lead_days, review_days=run.review_days),
        "trace": [render_values(day) for day in run.trace],
    }


def _simulate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = opt_store.InventoryOptStore(store).simulate_run(
        args.id, args.policy_id, at=cli.at_moment(args),
        shelf_life_days=args.shelf_life_days, opening_units=args.opening_units,
        history_days=args.history_days, notes=args.notes, actor=args.actor)
    record = result.record
    text = (f"{record.simulation_id}\tpolicy {record.policy_id}"
            f"\tdemand {record.total_demand}\tfulfilled {record.fulfilled_units}"
            f"\tunmet {record.unmet_units}\twasted {record.wastage_units}"
            f"\tfill_rate {record.fill_rate}\tclosing {record.closing_units}")
    cli.emit(args, _simulate_payload(result), text, out)
    return 1 if record.unmet_units else 0


def _age_payload(cell: opt_store.CellAgeProfile) -> dict[str, object]:
    profile = cell.profile
    return {
        "component_type": cell.component_type.value,
        "blood_group": cell.blood_group.value,
        "total_units": profile.total_units,
        "buckets": {bucket.value: profile.count(bucket) for bucket in AgeBucket},
        "shares": {b.value: _fraction(profile.share(b)) for b in AgeBucket},
        "mean_age_days": _fraction(profile.mean_age_days),
        "mean_remaining_days": _fraction(profile.mean_remaining_days),
        "freshness_index": _fraction(profile.freshness_index),
        "oldest_age_days": profile.oldest_age_days,
        "oldest_unit_id": cell.oldest_unit_id,
        "expired_unit_ids": list(cell.expired_unit_ids),
    }


def _age(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    cells = opt_store.InventoryOptStore(store).age_profiles(
        at=at, component_type=cli.parse_or_none(ComponentType, args.component_type),
        blood_group=cli.parse_or_none(BloodGroup, args.blood_group))
    expired = [unit_id for cell in cells for unit_id in cell.expired_unit_ids]
    payload: dict[str, object] = {
        "at": at.isoformat(), "cells": [_age_payload(cell) for cell in cells],
        "expired_unit_ids": expired}
    lines = [f"{cell.component_type.value}\t{cell.blood_group.value}"
             f"\tunits {cell.profile.total_units}\tfresh {cell.profile.fresh}"
             f"\tmid {cell.profile.mid}\tageing {cell.profile.ageing}"
             f"\told {cell.profile.old}\texpired {cell.profile.expired}"
             f"\tfreshness {cell.profile.freshness_index}" for cell in cells]
    cli.emit(args, payload, "\n".join(lines) or "no available stock", out)
    return 1 if expired else 0


AREA = cli.DbArea("inventory-opt", register, cli.area_run(
    {"par": _par, "simulate": _simulate, "age": _age}, "inventory-opt_command"))
