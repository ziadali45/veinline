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
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    add_page_arguments,
    at_moment,
    emit,
    emit_record,
    emit_records,
    log,
)
from veinline.cli.inventory_context import Handler, Stores
from veinline.cli.inventory_payloads import location_line, movement_line, unit_line
from veinline.failures import reject
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation
from veinline.placement_store import PlacementStore
from veinline.records import render_values
from veinline.stock_store import StockStore
from veinline.target_store import TargetStore
from veinline.temperature_store import TemperatureStore

if TYPE_CHECKING:
    from veinline.store import Store


def register(sub: SubParsers) -> None:
    commands = sub.add_parser(
        "inventory", help="storage locations, stock, and temperature"
    ).add_subparsers(dest="inventory_command", required=True)
    _register_locations(commands)
    _register_movements(commands)
    stock_commands.register_stock_commands(commands)
    temperature_commands.register_temperature_commands(commands)


def _register_locations(commands: SubParsers) -> None:
    location_add = commands.add_parser("location-add", help="register a storage location")
    location_add.add_argument("--id", required=True, help="unique location identifier")
    location_add.add_argument("--name", required=True, help="human-readable name")
    location_kind_help = (
        "refrigerator, freezer, platelet_incubator, quarantine_store, room_store, or transport_box"
    )
    location_add.add_argument("--kind", required=True, help=location_kind_help)
    location_add.add_argument("--temp-min", type=float, default=None, help="band minimum, Celsius")
    location_add.add_argument("--temp-max", type=float, default=None, help="band maximum, Celsius")
    location_add.add_argument("--capacity", type=int, required=True, help="capacity in units")
    add_notes_argument(location_add)
    location_listing = commands.add_parser("location-list", help="list storage locations")
    location_listing.add_argument("--kind", default=None)
    location_status_help = "active, maintenance, decommissioned"
    location_listing.add_argument("--status", default=None, help=location_status_help)
    add_page_arguments(location_listing)
    location_show = commands.add_parser("location-show", help="show a location and its occupancy")
    location_show.add_argument("location_id")
    location_status = commands.add_parser("location-status", help="change a location's status")
    location_status.add_argument("location_id")
    location_status.add_argument("status", help="active, maintenance, or decommissioned")


def _register_movements(commands: SubParsers) -> None:
    for name, help_text in (
        ("place", "place an unplaced unit into a location"),
        ("move", "move a placed unit to another location"),
    ):
        movement_parser = commands.add_parser(name, help=help_text)
        movement_parser.add_argument("unit_id")
        movement_parser.add_argument("location_id")
        movement_parser.add_argument("--reason", required=True, help="why the unit is moving")
        add_at_argument(movement_parser)
    movement_history = commands.add_parser("history", help="show a unit's movement history")
    movement_history.add_argument("unit_id")
    location_units = commands.add_parser("units", help="list units in a location, FEFO order")
    location_units.add_argument("location_id")
    add_page_arguments(location_units)


def _location_add(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    kind = LocationKind.parse(args.kind)
    if (args.temp_min is None) != (args.temp_max is None):
        reject("give both --temp-min/--temp-max", "incomplete_band")
    if args.temp_min is None and kind.operator_set_band:
        reject(f"{kind.value} band is operator-set", "band_required")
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
    emit_record(args, "location", location, location_line(location), out)
    return 0


def _location_list(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    locations = stores.locations.list_locations(
        kind=LocationKind.parse(args.kind) if args.kind else None,
        status=LocationStatus.parse(args.status) if args.status else None,
        limit=args.limit,
        offset=args.offset,
    )
    emit_records(args, "locations", locations, location_line, "no locations registered", out=out)
    return 0


def _location_show(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    location = stores.locations.get_location(args.location_id)
    occupancy = {s.value: n for s, n in stores.locations.occupancy(args.location_id).items()}
    occupancy_lines = [location_line(location)] + [f"{name}\t{n}" for name, n in occupancy.items()]
    shown: dict[str, object] = {"location": render_values(location), "occupancy": occupancy}
    emit(args, shown, "\n".join(occupancy_lines), out)
    return 0


def _location_status(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    location = stores.locations.transition_location(
        args.location_id, LocationStatus.parse(args.status), actor=args.actor
    )
    emit_record(args, "location", location, location_line(location), out)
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
    emit_record(args, "movement", movement, movement_line(movement), out)
    return 0


def _history(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    movements = stores.placements.unit_location_history(args.unit_id)
    movement_lines = [movement_line(movement) for movement in movements]
    history: dict[str, object] = {
        "unit_id": args.unit_id,
        "count": len(movements),
        "movements": [render_values(movement) for movement in movements],
    }
    emit(args, history, "\n".join(movement_lines) or f"{args.unit_id} has not moved", out)
    return 0


def _units(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    units = stores.placements.units_in_location(
        args.location_id, limit=args.limit, offset=args.offset
    )
    held_lines = [unit_line(unit) for unit in units]
    held: dict[str, object] = {
        "location_id": args.location_id,
        "count": len(units),
        "units": [render_values(unit) for unit in units],
    }
    emit(args, held, "\n".join(held_lines) or f"{args.location_id} holds no units", out)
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


def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    stores = Stores(
        LocationStore(store),
        PlacementStore(store),
        StockStore(store),
        TargetStore(store),
        TemperatureStore(store),
    )
    return _HANDLERS[args.inventory_command](args, stores, out)


AREA = DbArea("inventory", register, run)
