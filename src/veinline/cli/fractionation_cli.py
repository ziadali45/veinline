"""Plasma-for-fractionation commands.

``pool`` assembles quarantined frozen plasma of one class (recovered
or source, never mixed) against an exact target volume; a shortfall
or a pool still inside its 60-day inventory hold prints the full
payload and exits 1, so scripts alert while the pool stays recorded.
``ship`` sends a pool frozen to its fractionator once the hold has
ended; before that it ships nothing, prints the exact hold end, and
exits 1. ``summary`` exits 1 while any pool is short, quarantined,
recalled, or holding an out-of-band yield. Unusable input is exit 2.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import fractionation as frac
from veinline.cli import common as cli
from veinline.fractionation_store import FractionationStore
from veinline.records import render_values
from veinline.store import Store


def _pool_entry(store: FractionationStore, pool: frac.FractionationPool,
                ) -> dict[str, object]:
    return render_values(
        pool, shortfall_ml=max(pool.target_volume_ml - pool.total_volume_ml, 0),
        surplus_ml=max(pool.total_volume_ml - pool.target_volume_ml, 0),
        fill_fraction=cli.decimal_fraction_payload(
            Fraction(pool.total_volume_ml, pool.target_volume_ml)),
        members=[render_values(member) for member in store.members_for(pool.pool_id)])


def _pool_line(pool: frac.FractionationPool) -> str:
    shortfall = max(pool.target_volume_ml - pool.total_volume_ml, 0)
    line = (f"{pool.pool_id}\t{pool.plasma_class.value}\t{pool.status.value}"
            f"\t{pool.total_volume_ml}ml of {pool.target_volume_ml}ml target"
            f"\t{pool.unit_count} units\thold until {pool.hold_until.isoformat()}")
    return line + (f"\tshortfall {shortfall}ml" if shortfall else "")


def _pool(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pools = FractionationStore(store)
    at = cli.at_moment(args)
    outcome = pools.assemble_pool(args.id, tuple(args.units), args.target_ml,
                                  at=at, actor=args.actor, notes=args.notes)
    held = outcome.held_at(at)
    reasons = []
    if outcome.shortfall_ml:
        reasons.append("pool_shortfall")
    if held:
        reasons.append("inventory_hold")
    payload: dict[str, object] = {
        "pool": _pool_entry(pools, outcome.pool), "held": held,
        "meets_target": outcome.assessment.meets_target, "reason_codes": reasons}
    text = _pool_line(outcome.pool)
    if reasons:
        text += f"\t{', '.join(reasons)}"
    cli.emit(args, payload, text, out)
    return 1 if reasons else 0


def _ship(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pools = FractionationStore(store)
    outcome = pools.ship_pool(
        args.id, args.pool, args.fractionator,
        celsius=cli.exact_fraction(args.celsius, "celsius"),
        at=cli.at_moment(args), actor=args.actor, notes=args.notes)
    payload: dict[str, object] = {
        "shipped": outcome.shipped, "pool": _pool_entry(pools, outcome.pool),
        "shipment": (render_values(outcome.shipment)
                     if outcome.shipment is not None else None),
        "reason_codes": list(outcome.reason_codes)}
    if outcome.shipment is not None:
        shipment = outcome.shipment
        text = (f"{shipment.shipment_id}\t{shipment.pool_id}\t{shipment.volume_ml}ml"
                f"\tto {shipment.fractionator}\tat {shipment.celsius} C")
    else:
        text = (f"{outcome.pool.pool_id}\tnot shipped\tinventory_hold"
                f"\thold until {outcome.pool.hold_until.isoformat()}")
    cli.emit(args, payload, text, out)
    return 0 if outcome.shipped else 1


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = FractionationStore(store).summary(cli.at_moment(args))
    payload: dict[str, object] = {
        **render_values(summary), "needs_attention": summary.needs_attention}
    state = "needs attention" if summary.needs_attention else "in order"
    text = (f"pools {summary.pools}\tassembled {summary.assembled}"
            f"\tshipped {summary.shipped}\tquarantined {summary.quarantined}"
            f"\trecalled {summary.recalled}"
            f"\trecovered {summary.recovered_volume_ml}ml"
            f"\tsource {summary.source_volume_ml}ml"
            f"\theld {summary.held_pools}"
            f"\tshortfall {summary.shortfall_ml}ml"
            f" in {summary.shortfall_pools} pools"
            f"\tyields {summary.yields_recorded}"
            f" ({summary.yields_out_of_band} out of band)"
            f"\tlookback cases {summary.lookback_cases}\t{state}")
    cli.emit(args, payload, text, out)
    return 1 if summary.needs_attention else 0


def _yield(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = FractionationStore(store).record_yield(
        args.id, args.pool, frac.ProductKind.parse(args.product),
        cli.exact_fraction(args.actual, "actual"),
        at=cli.at_moment(args), actor=args.actor, notes=args.notes)
    record = outcome.record
    payload: dict[str, object] = {
        "yield": render_values(
            record, unit=record.product.unit_label,
            recovery_fraction=cli.decimal_fraction_payload(record.recovery)),
        "in_band": outcome.assessment.in_band}
    text = (f"{record.yield_id}\t{record.pool_id}\t{record.product.value}"
            f"\t{record.actual}{record.product.unit_label}"
            f" of {record.expected}{record.product.unit_label} expected"
            f"\trecovery {record.recovery}\t{record.standing.value}")
    cli.emit(args, payload, text, out)
    return 0 if outcome.assessment.in_band else 1


def _lookback(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = FractionationStore(store).lookback(
        args.donation_id, at=cli.at_moment(args), actor=args.actor,
        notes=args.notes)
    payload: dict[str, object] = {
        "donation_id": outcome.donation_id, "affected": outcome.affected,
        "cases": [render_values(case) for case in outcome.cases],
        "exposures": [{
            "implicated_units": [m.unit_id for m in exposure.implicated],
            "exposed_units": [m.unit_id for m in exposure.exposed],
            "implicated_volume_ml": exposure.implicated_volume_ml,
            "total_volume_ml": exposure.total_volume_ml,
            "exposure_fraction": cli.decimal_fraction_payload(
                exposure.exposure_fraction)}
            for exposure in outcome.exposures],
        "count": len(outcome.cases)}
    lines = [f"{case.case_id}\t{case.pool_id}\t{case.pool_status.value}"
             f"\timplicated {case.implicated_volume_ml}ml"
             f"\texposure {case.exposure_fraction}"
             for case in outcome.cases]
    cli.emit(args, payload,
             "\n".join(lines) or f"{outcome.donation_id} implicates no pool", out)
    return 1 if outcome.affected else 0


def _pools(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pools = FractionationStore(store)
    records = pools.list_pools(
        status=cli.parse_or_none(frac.PoolStatus, args.status),
        plasma_class=cli.parse_or_none(frac.PlasmaClass, args.plasma_class),
        **cli.page_kwargs(args))
    return cli.emit_listing(
        args, "pools", [_pool_entry(pools, pool) for pool in records],
        [_pool_line(pool) for pool in records], "no fractionation pools", out=out)


def _show(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    pools = FractionationStore(store)
    pool = pools.get_pool(args.pool_id)
    shipment = pools.shipment_for(pool.pool_id)
    yields = pools.yields_for(pool.pool_id)
    payload: dict[str, object] = {
        "pool": _pool_entry(pools, pool),
        "shipment": render_values(shipment) if shipment is not None else None,
        "yields": [render_values(item, unit=item.product.unit_label)
                   for item in yields]}
    lines = [_pool_line(pool)]
    if shipment is not None:
        lines.append(f"shipped {shipment.shipment_id} to {shipment.fractionator}"
                     f" at {shipment.celsius} C")
    lines.extend(f"yield {item.product.value} {item.actual}{item.product.unit_label}"
                 f" recovery {item.recovery} {item.standing.value}"
                 for item in yields)
    return cli.emit(args, payload, "\n".join(lines), out)


def register_fractionation(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "fractionation", "plasma pools for fractionation, shipment, yield")
    pool = commands.add_parser("pool", help="assemble one pool of plasma units")
    pool.add_argument("--id", required=True)
    pool.add_argument("--target-ml", type=int, required=True,
                      help="exact target volume in millilitres")
    pool.add_argument("units", nargs="+", help="quarantined frozen plasma unit ids")
    cli.add_mutation_arguments(pool)
    ship = commands.add_parser("ship", help="ship a pool to its fractionator")
    ship.add_argument("--id", required=True)
    ship.add_argument("--pool", required=True)
    ship.add_argument("--fractionator", required=True)
    ship.add_argument("--celsius", required=True,
                      help="exact shipment temperature, at or below -20")
    cli.add_mutation_arguments(ship)
    summary = commands.add_parser("summary", help="fractionation standing")
    cli.add_at_argument(summary)
    yield_cmd = commands.add_parser("yield", help="record a product yield for a pool")
    yield_cmd.add_argument("--id", required=True)
    yield_cmd.add_argument("--pool", required=True)
    yield_cmd.add_argument("--product", required=True,
                           help="albumin, immunoglobulin, factor_viii, fibrinogen")
    yield_cmd.add_argument("--actual", required=True,
                           help="exact actual yield, e.g. 8.8")
    cli.add_mutation_arguments(yield_cmd)
    lookback = commands.add_parser(
        "lookback", help="implicate pools a reactive donation joined")
    lookback.add_argument("donation_id")
    cli.add_mutation_arguments(lookback)
    pools = commands.add_parser("pools", help="list fractionation pools")
    pools.add_argument("--status", default=None,
                       help="assembled, shipped, quarantined, recalled")
    pools.add_argument("--plasma-class", default=None, help="recovered or source")
    cli.add_page_arguments(pools)
    show = commands.add_parser("show", help="one pool with shipment and yields")
    show.add_argument("pool_id")


_HANDLERS = {"pool": _pool, "ship": _ship, "summary": _summary,
             "yield": _yield, "lookback": _lookback, "pools": _pools,
             "show": _show}

AREA = cli.DbArea("fractionation", register_fractionation,
                  cli.area_run(_HANDLERS, "fractionation_command"))
