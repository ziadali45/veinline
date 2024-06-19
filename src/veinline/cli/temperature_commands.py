"""Temperature commands: readings, excursions, excursion holds."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli.common import emit
from veinline.cli.inventory_context import (
    AT_HELP,
    Handler,
    Stores,
    at_moment,
    emit_lines,
    optional_moment,
)
from veinline.cli.inventory_payloads import excursion_line, excursion_payload, reading_payload


def register_temperature_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    record = commands.add_parser("temperature-record", help="record a temperature reading")
    record.add_argument("location_id")
    record.add_argument("--celsius", type=float, required=True)
    record.add_argument("--at", default=None, help=AT_HELP)
    record.add_argument("--notes", default="")
    listing = commands.add_parser("temperature-list", help="list temperature readings")
    listing.add_argument("location_id")
    listing.add_argument("--since", default=None, help=AT_HELP)
    listing.add_argument("--until", default=None, help=AT_HELP)
    listing.add_argument("--limit", type=int, default=500)
    excursions = commands.add_parser(
        "excursions", help="out-of-band runs for a location; exits 1 when any are found"
    )
    excursions.add_argument("location_id")
    excursions.add_argument("--since", default=None, help=AT_HELP)
    excursions.add_argument("--until", default=None, help=AT_HELP)
    flag = commands.add_parser(
        "flag-excursion", help="hold available units present during an excursion"
    )
    flag.add_argument("location_id")
    flag.add_argument("--at", default=None, help=AT_HELP)
    flag.add_argument("--since", default=None, help=AT_HELP)


def temperature_record(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    reading = stores.temperature.record_reading(
        args.location_id, args.celsius, actor=args.actor, at=at_moment(args), notes=args.notes
    )
    text = (
        f"recorded {reading.celsius} C at {reading.location_id} ({reading.recorded_at.isoformat()})"
    )
    emit(args, {"reading": reading_payload(reading)}, text, out)
    return 0


def temperature_list(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    readings = stores.temperature.list_readings(
        args.location_id,
        since=optional_moment(args.since, "since"),
        until=optional_moment(args.until, "until"),
        limit=args.limit,
    )
    lines = [f"{r.recorded_at.isoformat()}\t{r.celsius} C\t{r.actor}" for r in readings] or [
        f"no readings for {args.location_id}"
    ]
    emit_lines(
        args,
        {
            "location_id": args.location_id,
            "count": len(readings),
            "readings": [reading_payload(r) for r in readings],
        },
        lines,
        out,
    )
    return 0


def excursions(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    found = stores.temperature.excursions(
        args.location_id,
        since=optional_moment(args.since, "since"),
        until=optional_moment(args.until, "until"),
    )
    lines = [excursion_line(item) for item in found] or [f"no excursions at {args.location_id}"]
    emit_lines(
        args,
        {
            "location_id": args.location_id,
            "count": len(found),
            "excursions": [excursion_payload(e) for e in found],
        },
        lines,
        out,
    )
    return 1 if found else 0


def flag_excursion(args: argparse.Namespace, stores: Stores, out: TextIO) -> int:
    held = stores.temperature.flag_excursion_units(
        args.location_id,
        actor=args.actor,
        at=at_moment(args),
        since=optional_moment(args.since, "since"),
    )
    lines = [f"held {unit_id}" for unit_id in held] or ["no units held"]
    emit_lines(
        args,
        {"location_id": args.location_id, "count": len(held), "held_unit_ids": list(held)},
        lines,
        out,
    )
    return 0


HANDLERS: dict[str, Handler] = {
    "temperature-record": temperature_record,
    "temperature-list": temperature_list,
    "excursions": excursions,
    "flag-excursion": flag_excursion,
}
