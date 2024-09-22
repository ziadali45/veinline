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
    emit,
    emit_record,
)
from veinline.cli.inventory_context import Handler, Stores, optional_moment
from veinline.cli.inventory_payloads import excursion_line, excursion_payload
from veinline.records import render_values


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default=None, help=DATETIME_HELP)
    parser.add_argument("--until", default=None, help=DATETIME_HELP)


def _window(args: argparse.Namespace) -> tuple[datetime | None, datetime | None]:
    return optional_moment(args.since, "since"), optional_moment(args.until, "until")


def register_temperature_commands(
    commands: SubParsers,
) -> None:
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
    readings_payload: dict[str, object] = {
        "location_id": args.location_id,
        "count": len(readings),
        "readings": [render_values(reading) for reading in readings],
    }
    readings_text = "\n".join(reading_lines) or f"no readings for {args.location_id}"
    emit(args, readings_payload, readings_text, out)
    return 0


def excursions(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    since, until = _window(args)
    found = stores.temperature.excursions(args.location_id, since=since, until=until)
    excursion_lines = [excursion_line(item) for item in found]
    excursions_payload: dict[str, object] = {
        "location_id": args.location_id,
        "count": len(found),
        "excursions": [excursion_payload(excursion) for excursion in found],
    }
    excursions_text = "\n".join(excursion_lines) or f"no excursions at {args.location_id}"
    emit(args, excursions_payload, excursions_text, out)
    return 1 if found else 0


def flag_excursion(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    held = stores.temperature.flag_excursion_units(
        args.location_id,
        actor=args.actor,
        at=at_moment(args),
        since=optional_moment(args.since, "since"),
    )
    held_lines = [f"held {unit_id}" for unit_id in held]
    held_payload: dict[str, object] = {
        "location_id": args.location_id,
        "count": len(held),
        "held_unit_ids": list(held),
    }
    emit(args, held_payload, "\n".join(held_lines) or "no units held", out)
    return 0


HANDLERS: dict[str, Handler] = {
    "temperature-record": temperature_record,
    "temperature-list": temperature_list,
    "excursions": excursions,
    "flag-excursion": flag_excursion,
}
