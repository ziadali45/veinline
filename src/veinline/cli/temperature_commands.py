"""Temperature commands: readings, excursions, excursion holds."""

from __future__ import annotations

import argparse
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


def register_temperature_commands(
    commands: SubParsers,
) -> None:
    record = commands.add_parser("temperature-record", help="record a temperature reading")
    record.add_argument("location_id")
    record.add_argument("--celsius", type=float, required=True)
    add_at_argument(record)
    add_notes_argument(record)
    listing = commands.add_parser("temperature-list", help="list temperature readings")
    listing.add_argument("location_id")
    listing.add_argument("--since", default=None, help=DATETIME_HELP)
    listing.add_argument("--until", default=None, help=DATETIME_HELP)
    listing.add_argument("--limit", type=int, default=500)
    excursions = commands.add_parser(
        "excursions", help="out-of-band runs for a location; exits 1 when any are found"
    )
    excursions.add_argument("location_id")
    excursions.add_argument("--since", default=None, help=DATETIME_HELP)
    excursions.add_argument("--until", default=None, help=DATETIME_HELP)
    flag = commands.add_parser(
        "flag-excursion", help="hold available units present during an excursion"
    )
    flag.add_argument("location_id")
    add_at_argument(flag)
    flag.add_argument("--since", default=None, help=DATETIME_HELP)


def temperature_record(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    reading = stores.temperature.record_reading(
        args.location_id, args.celsius, actor=args.actor, at=at_moment(args), notes=args.notes
    )
    recorded_at = reading.recorded_at.isoformat()
    recorded_text = f"recorded {reading.celsius} C at {reading.location_id} ({recorded_at})"
    emit_record(args, "reading", reading, recorded_text, out)
    return 0


def temperature_list(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    readings = stores.temperature.list_readings(
        args.location_id,
        since=optional_moment(args.since, "since"),
        until=optional_moment(args.until, "until"),
        limit=args.limit,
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
    found = stores.temperature.excursions(
        args.location_id,
        since=optional_moment(args.since, "since"),
        until=optional_moment(args.until, "until"),
    )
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
