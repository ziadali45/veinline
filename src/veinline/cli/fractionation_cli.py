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


_HANDLERS = {"pool": _pool, "ship": _ship, "summary": _summary}

AREA = cli.DbArea("fractionation", register_fractionation,
                  cli.area_run(_HANDLERS, "fractionation_command"))
