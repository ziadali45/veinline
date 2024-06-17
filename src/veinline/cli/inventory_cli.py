"""Inventory commands: locations, placement, stock, temperature.

Exit-code contract for negative answers: ``shortages`` exits 1 when
any targeted cell is short, ``fefo`` exits 1 when no issuable unit
matches, and ``excursions`` exits 1 when excursions are found. The
answer is still printed (text or JSON) in each case. Datetime flags
take ISO values; naive values are read as UTC. Stock and temperature
subcommands live in their own modules; this one owns locations,
placement, and dispatch.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.cli import stock_commands, temperature_commands
from veinline.cli.common import emit, log, require_store
from veinline.cli.inventory_context import AT_HELP, Handler, Stores, at_moment, emit_lines
from veinline.cli.inventory_payloads import (
    location_line,
    location_payload,
    movement_line,
    movement_payload,
    unit_line,
    unit_payload,
)
from veinline.errors import ValidationError
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.placement_store import PlacementStore
from veinline.stock_store import StockStore
from veinline.target_store import TargetStore
from veinline.temperature_store import TemperatureStore

if TYPE_CHECKING:
    from veinline.store import Store

COMMAND = "inventory"
NEEDS_DB = True


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    commands = sub.add_parser(
        "inventory", help="storage locations, stock, and temperature"
    ).add_subparsers(dest="inventory_command", required=True)
    _register_locations(commands)
    _register_movements(commands)
    stock_commands.register_stock_commands(commands)
    temperature_commands.register_temperature_commands(commands)


def _register_locations(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    add = commands.add_parser("location-add", help="register a storage location")
    add.add_argument("--id", required=True, help="unique location identifier")
    add.add_argument("--name", required=True, help="human-readable name")
    add.add_argument(
        "--kind",
        required=True,
        help="refrigerator, freezer, "
        "platelet_incubator, quarantine_store, room_store, or transport_box",
    )
    add.add_argument("--temp-min", type=float, default=None, help="band minimum, Celsius")
    add.add_argument("--temp-max", type=float, default=None, help="band maximum, Celsius")
    add.add_argument("--capacity", type=int, required=True, help="capacity in units")
    add.add_argument("--notes", default="")
    listing = commands.add_parser("location-list", help="list storage locations")
    listing.add_argument("--kind", default=None)
    listing.add_argument("--status", default=None, help="active, maintenance, decommissioned")
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)
    show = commands.add_parser("location-show", help="show a location and its occupancy")
    show.add_argument("location_id")
    status = commands.add_parser("location-status", help="change a location's status")
    status.add_argument("location_id")
    status.add_argument("status", help="active, maintenance, or decommissioned")


def _register_movements(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    for name, help_text in (
        ("place", "place an unplaced unit into a location"),
        ("move", "move a placed unit to another location"),
    ):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("unit_id")
        parser.add_argument("location_id")
        parser.add_argument("--reason", required=True, help="why the unit is moving")
        parser.add_argument("--at", default=None, help=AT_HELP)
    history = commands.add_parser("history", help="show a unit's movement history")
    history.add_argument("unit_id")
    units = commands.add_parser("units", help="list units in a location, FEFO order")
    units.add_argument("location_id")
    units.add_argument("--limit", type=int, default=100)
    units.add_argument("--offset", type=int, default=0)


def _location_add(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    kind = LocationKind.parse(args.kind)
    if (args.temp_min is None) != (args.temp_max is None):
        raise ValidationError("give both --temp-min/--temp-max", code="incomplete_band")
    if args.temp_min is None and kind.operator_set_band:
        raise ValidationError(f"{kind.value} band is operator-set", code="band_required")
    low, high = (args.temp_min, args.temp_max) if args.temp_min is not None else kind.envelope
    location = stores.locations.create_location(
        StorageLocation(
            location_id=args.id,
            name=args.name,
            kind=kind,
            temp_min_celsius=float(low),
            temp_max_celsius=float(high),
            capacity_units=args.capacity,
            notes=args.notes,
        ),
        actor=args.actor,
    )
    log.info("inventory.location_added", location_id=location.location_id, actor=args.actor)
    emit(args, {"location": location_payload(location)}, location_line(location), out)
    return 0


def _location_list(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    locations = stores.locations.list_locations(
        kind=LocationKind.parse(args.kind) if args.kind else None,
        status=LocationStatus.parse(args.status) if args.status else None,
        limit=args.limit,
        offset=args.offset,
    )
    lines = [location_line(item) for item in locations] or ["no locations registered"]
    emit_lines(
        args,
        {"locations": [location_payload(i) for i in locations], "count": len(locations)},
        lines,
        out,
    )
    return 0


def _location_show(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    location = stores.locations.get_location(args.location_id)
    occupancy = {s.value: n for s, n in stores.locations.occupancy(args.location_id).items()}
    lines = [location_line(location)] + [f"{name}\t{n}" for name, n in occupancy.items()]
    emit_lines(args, {"location": location_payload(location), "occupancy": occupancy}, lines, out)
    return 0


def _location_status(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    location = stores.locations.transition_location(
        args.location_id, LocationStatus.parse(args.status), actor=args.actor
    )
    emit(args, {"location": location_payload(location)}, location_line(location), out)
    return 0


def _relocate(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    operation = (
        stores.placements.place_unit
        if args.inventory_command == "place"
        else stores.placements.move_unit
    )
    movement = operation(
        args.unit_id, args.location_id, actor=args.actor, at=at_moment(args), reason=args.reason
    )
    log.info("inventory.moved", unit_id=args.unit_id, to=args.location_id, actor=args.actor)
    emit(args, {"movement": movement_payload(movement)}, movement_line(movement), out)
    return 0


def _history(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    movements = stores.placements.unit_location_history(args.unit_id)
    lines = [movement_line(m) for m in movements] or [f"{args.unit_id} has not moved"]
    emit_lines(
        args,
        {
            "unit_id": args.unit_id,
            "count": len(movements),
            "movements": [movement_payload(m) for m in movements],
        },
        lines,
        out,
    )
    return 0


def _units(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    units = stores.placements.units_in_location(
        args.location_id, limit=args.limit, offset=args.offset
    )
    lines = [unit_line(unit) for unit in units] or [f"{args.location_id} holds no units"]
    emit_lines(
        args,
        {
            "location_id": args.location_id,
            "count": len(units),
            "units": [unit_payload(u) for u in units],
        },
        lines,
        out,
    )
    return 0


_HANDLERS: dict[str, Handler] = {
    "location-add": _location_add,
    "location-list": _location_list,
    "location-show": _location_show,
    "location-status": _location_status,
    "place": _relocate,
    "move": _relocate,
    "history": _history,
    "units": _units,
    **stock_commands.HANDLERS,
    **temperature_commands.HANDLERS,
}


def run(args: argparse.Namespace, store_or_none: Store | None, out: TextIO) -> int:
    store = require_store(store_or_none)
    stores = Stores(
        LocationStore(store),
        PlacementStore(store),
        StockStore(store),
        TargetStore(store),
        TemperatureStore(store),
    )
    return _HANDLERS[args.inventory_command](args, stores, out)
