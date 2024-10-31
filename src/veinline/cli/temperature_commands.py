"""Temperature commands: readings, excursions, excursion holds."""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import TextIO

from veinline.cli.common import (
    DATETIME_HELP,
    SubParsers,
    add_at_argument,
    add_notes_argument,
    at_moment,
    emit_record,
    emit_scoped_listing,
)
from veinline.cli.inventory_context import Handler, Stores
from veinline.cli.inventory_payloads import excursion_line, excursion_payload
from veinline.records import render_values
from veinline.timeutil import parse_datetime_or_none


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default=None, help=DATETIME_HELP)
    parser.add_argument("--until", default=None, help=DATETIME_HELP)


def _window(args: argparse.Namespace) -> tuple[datetime | None, datetime | None]:
    return parse_datetime_or_none(args.since, "since"), parse_datetime_or_none(args.until, "until")


def register_temperature_commands(commands: SubParsers) -> None:
    reading_record = commands.add_parser("temperature-record", help="record a temperature reading")
    reading_record.add_argument("location_id")
    reading_record.add_argument("--celsius", type=float, required=True)
    add_at_argument(reading_record)
    add_notes_argument(reading_record)
    reading_listing = commands.add_parser("temperature-list", help="list temperature readings")
    reading_listing.add_argument("location_id")
    _add_window_arguments(reading_listing)
    reading_listing.add_argument("--limit", type=int, default=500)
    excursion_help = "out-of-band runs for a location; exits 1 when any are found"
    excursion_listing = commands.add_parser("excursions", help=excursion_help)
    excursion_listing.add_argument("location_id")
    _add_window_arguments(excursion_listing)
    flag_help = "hold available units present during an excursion"
    excursion_flag = commands.add_parser("flag-excursion", help=flag_help)
    excursion_flag.add_argument("location_id")
    add_at_argument(excursion_flag)
    excursion_flag.add_argument("--since", default=None, help=DATETIME_HELP)


def temperature_record(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    reading = stores.temperature.record_reading(
        args.location_id, args.celsius, actor=args.actor, at=at_moment(args), notes=args.notes
    )
    recorded_at = reading.recorded_at.isoformat()
    recorded_text = f"recorded {reading.celsius} C at {reading.location_id} ({recorded_at})"
    emit_record(args, "reading", reading, recorded_text, out)
    return 0


def temperature_list(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    since, until = _window(args)
    readings = stores.temperature.list_readings(
        args.location_id, since=since, until=until, limit=args.limit
    )
    reading_lines = [f"{r.recorded_at.isoformat()}\t{r.celsius} C\t{r.actor}" for r in readings]
    emit_scoped_listing(args, "readings", [render_values(r) for r in readings], reading_lines,
                        f"no readings for {args.location_id}", out=out,
                        location_id=args.location_id)
    return 0


def excursions(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    since, until = _window(args)
    found = stores.temperature.excursions(args.location_id, since=since, until=until)
    emit_scoped_listing(args, "excursions", [excursion_payload(e) for e in found],
                        [excursion_line(item) for item in found],
                        f"no excursions at {args.location_id}", out=out,
                        location_id=args.location_id)
    return 1 if found else 0


def flag_excursion(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    held = stores.temperature.flag_excursion_units(
        args.location_id, actor=args.actor, at=at_moment(args),
        since=parse_datetime_or_none(args.since, "since"),
    )
    emit_scoped_listing(args, "held_unit_ids", list(held),
                        [f"held {unit_id}" for unit_id in held], "no units held", out=out,
                        location_id=args.location_id)
    return 0


HANDLERS: dict[str, Handler] = {
    "temperature-record": temperature_record, "temperature-list": temperature_list,
    "excursions": excursions, "flag-excursion": flag_excursion,
}
