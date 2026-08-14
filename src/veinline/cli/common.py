"""Shared CLI plumbing: output emission and the module contract.

Each command area module exports one ``AREA`` value: a ``DbArea``
whose handler receives an open store, or a ``PureArea`` for questions
that need no database. The package
``__init__`` owns the top-level parser and dispatch; area modules own
their flags and formatting and call domain/store APIs only. Paging
flags and list emission also live here so every area spells them the
same way.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction
from typing import TYPE_CHECKING, TextIO, TypeAlias, TypeVar

import structlog

from veinline.failures import reject
from veinline.records import RecordT, render_values
from veinline.timeutil import parse_date_or_none, parse_datetime, utc_now
from veinline.validation import ParseableEnum

if TYPE_CHECKING:
    from veinline.donors import Eligibility
    from veinline.store import Store

log: structlog.stdlib.BoundLogger = structlog.get_logger("veinline")


# _SubParsersAction is subscriptable only in typeshed, so the
# alias is a string at runtime and a real type for mypy.
SubParsers: TypeAlias = "argparse._SubParsersAction[argparse.ArgumentParser]"
Register: TypeAlias = "Callable[[SubParsers], None]"


@dataclass(frozen=True)
class _AreaBase:
    name: str
    register: Register


@dataclass(frozen=True)
class DbArea(_AreaBase):
    """A command area whose handler receives an open store."""

    run: Callable[[argparse.Namespace, Store, TextIO], int]


@dataclass(frozen=True)
class PureArea(_AreaBase):
    """A command area answered from domain rules alone, no database."""

    run: Callable[[argparse.Namespace, TextIO], int]


Area = DbArea | PureArea

# Store is type-checking-only here, so the alias is a string at runtime.
Handler: TypeAlias = "Callable[[argparse.Namespace, Store, TextIO], int]"


def area_run(
    handlers: Mapping[str, Handler], command_attr: str
) -> Callable[[argparse.Namespace, Store, TextIO], int]:
    """Build an area's ``run`` from its subcommand handler table."""

    def run(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        return handlers[getattr(args, command_attr)](args, store, out)

    return run


def command_group(sub: SubParsers, name: str, help_text: str) -> SubParsers:
    """Register one command area and return its subcommand parsers.

    Every area spells this the same way: a parser named for the area
    whose required subcommands land in ``<name>_command``, which is
    the attribute ``area_run`` dispatches on.
    """
    area = sub.add_parser(name, help=help_text)
    return area.add_subparsers(dest=f"{name}_command", required=True)


def emit(args: argparse.Namespace, payload: dict[str, object], text: str, out: TextIO) -> int:
    """Write one result as JSON (``--json``) or human text; exit code 0.

    Handlers end ``return emit(...)`` (likewise the listing/record
    variants below, and ``emit_eligibility`` with its 0/1 verdict),
    so the success exit code is spelled once here.
    """
    if args.json:
        out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        out.write(text + "\n")
    return 0


def emit_verdict(args: argparse.Namespace, payload: dict[str, object], text: str,
                 out: TextIO, *, ok: bool) -> int:
    """Emit one result; exit 0 when ``ok``, else 1 (needs attention)."""
    emit(args, payload, text, out)
    return 0 if ok else 1


def rounded_decimal_text(value: Decimal) -> str:
    """Decimal text rounded to six places, plain notation."""
    with localcontext() as context:
        context.prec = 28
        rounded = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return format(rounded.normalize(), "f") if rounded else "0"


def fraction_payload(value: Fraction | None, *, decimal: bool = False) -> dict[str, object] | None:
    """Exact fraction as JSON: spelling, parts, optionally a decimal.

    The decimal (rounded to six places) is for readers who need a
    magnitude at a glance; the fraction beside it stays authoritative.
    """
    if value is None:
        return None
    payload: dict[str, object] = {"fraction": str(value), "numerator": value.numerator,
                                  "denominator": value.denominator}
    if decimal:
        magnitude = Decimal(value.numerator) / Decimal(value.denominator)
        payload["decimal"] = rounded_decimal_text(magnitude)
    return payload


def decimal_fraction_payload(value: Fraction | None) -> dict[str, object] | None:
    """Exact fraction payload with its rounded decimal alongside."""
    return fraction_payload(value, decimal=True)


def _parsed_fraction(text: str, field: str, noun: str) -> Fraction:
    try:
        return Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"{field} {text!r} is not {noun}", f"bad_{field}")


def exact_fraction(text: str, field: str) -> Fraction:
    """Parse ``3/10`` or ``0.3`` exactly; refuse anything else."""
    return _parsed_fraction(text, field, "an exact fraction")


def percent_fraction(text: str, field: str) -> Fraction:
    """Parse a percent exactly: ``97.5`` is 39/40, never a float."""
    return _parsed_fraction(text, field, "a percent") / 100


def iso_or_none(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


DATETIME_HELP = "ISO datetime, YYYY-MM-DDTHH:MM; naive values are read as UTC"


def page_kwargs(args: argparse.Namespace) -> dict[str, int]:
    """Paging flags as store keyword arguments."""
    return {"limit": args.limit, "offset": args.offset}


EnumT = TypeVar("EnumT", bound=ParseableEnum)


def parse_or_none(enum_type: type[EnumT], text: str | None) -> EnumT | None:
    """Parse an optional enum flag; absent stays absent."""
    return enum_type.parse(text) if text else None


def add_component_type_argument(parser: argparse.ArgumentParser, *, required: bool = False,
                                default: str | None = None) -> None:
    parser.add_argument("--component-type", required=required, default=default,
                        help="whole_blood, red_cells, plasma, platelets, cryoprecipitate")


def add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0)


def add_at_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--at", default=None, help=DATETIME_HELP)


def add_patient_ref_argument(parser: argparse.ArgumentParser) -> None:
    """The opaque hospital reference a patient is registered under."""
    parser.add_argument("--ref", required=True, help="hospital patient reference, never a name")


def add_patient_argument(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    """A registered patient's reference, required or as a filter."""
    if required:
        parser.add_argument("--patient", required=True, help="registered patient reference")
    else:
        parser.add_argument("--patient", default=None, help="registered patient reference")


def add_notes_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--notes", default="")


def add_snapshot_record_arguments(parser: argparse.ArgumentParser) -> None:
    """Donor, moment, correction, and notes flags snapshot records share.

    Phenotype and genotype panels are both recorded whole for one
    donor, with a correction reason when an established result is
    overturned; both spell those flags identically.
    """
    parser.add_argument("donor_id")
    add_datetime_argument(parser, "--tested-at")
    parser.add_argument("--correction-reason", default="",
                        help="required when correcting an established result")
    add_notes_argument(parser)


def add_mutation_arguments(parser: argparse.ArgumentParser) -> None:
    """Notes and moment flags every audited mutation spells alike."""
    add_notes_argument(parser)
    add_at_argument(parser)


def add_datetime_argument(
    parser: argparse.ArgumentParser, flag: str, *, required: bool = False, dest: str | None = None
) -> None:
    """Add an ISO-datetime flag with the shared help spelling."""
    parser.add_argument(flag, dest=dest, required=required, default=None, help=DATETIME_HELP)


def moment_or_now(text: str | None, field: str) -> datetime:
    """Parse an optional datetime flag, defaulting to now."""
    return parse_datetime(text, field) if text else utc_now()


def at_moment(args: argparse.Namespace) -> datetime:
    """The ``--at`` moment of a mutating command, defaulting to now."""
    return moment_or_now(args.at, "at")


def on_date(args: argparse.Namespace) -> date:
    """The ``--on`` as-of date of a report, defaulting to today (UTC)."""
    return parse_date_or_none(args.on, "on") or utc_now().date()


def emit_listing(
    args: argparse.Namespace, key: str, entries: list[dict[str, object]], lines: list[str],
    empty_text: str, *, out: TextIO,
) -> int:
    return emit(args, {key: entries, "count": len(entries)},
                "\n".join(lines) or empty_text, out)


def emit_scoped_listing(
    args: argparse.Namespace, key: str, entries: list[dict[str, object]] | list[str],
    lines: list[str], empty_text: str, *, out: TextIO, **scope: object,
) -> int:
    """Emit a listing scoped to one owner, with its count alongside."""
    payload: dict[str, object] = {**scope, key: entries, "count": len(entries)}
    return emit(args, payload, "\n".join(lines) or empty_text, out)


def emit_eligibility(
    args: argparse.Namespace, donor_id: str, on: date, result: Eligibility, *, out: TextIO,
    extra: dict[str, object] | None = None,
) -> int:
    """Emit one eligibility verdict; exit 1 when not eligible.

    Both assessment entry points (the pure donor question and the
    recorded donation assessment) answer with this same payload and
    wording; the recorded one adds its own identifiers via ``extra``.
    """
    payload: dict[str, object] = {
        "donor_id": donor_id,
        "on": on.isoformat(),
        "eligible": result.eligible,
        "reason_codes": list(result.reason_codes),
        "reassess_on": iso_or_none(result.reassess_on),
        "notes": list(result.notes),
        **(extra or {}),
    }
    if result.eligible:
        text = f"{donor_id} is eligible to donate on {on.isoformat()}"
    else:
        text = f"{donor_id} is not eligible on {on.isoformat()}: " + ", ".join(result.reason_codes)
        if result.reassess_on:
            text += f" (reassess on {result.reassess_on.isoformat()})"
    emit(args, payload, text, out)
    return 0 if result.eligible else 1


def emit_record(
    args: argparse.Namespace, key: str, record: object, text: str, out: TextIO
) -> int:
    """Emit one record under ``key`` with its human-readable line."""
    return emit(args, {key: render_values(record)}, text, out)


def emit_records(
    args: argparse.Namespace, key: str, records: Sequence[RecordT],
    line: Callable[[RecordT], str], empty_text: str, *, out: TextIO,
) -> int:
    """Emit a listing of records, one rendered entry and line each."""
    entries = [render_values(record) for record in records]
    return emit_listing(args, key, entries, [line(record) for record in records],
                        empty_text, out=out)


def enum_help(enum_type: type[ParseableEnum]) -> str:
    """Enum values comma-joined, for ``--help`` text listing choices."""
    return ", ".join(str(member.value) for member in enum_type)


def add_command(commands: SubParsers, verb: str, help_text: str, *positionals: str,
                mutation: bool = False, at: bool = False,
                page: bool = False) -> argparse.ArgumentParser:
    """One subcommand parser with its positional ids and shared flags.

    Areas whose subcommand is just an identifier plus the shared
    mutation/moment/paging flags spell it through here; a parser
    with flags of its own still adds them on the returned parser.
    """
    parser = commands.add_parser(verb, help=help_text)
    for positional in positionals:
        parser.add_argument(positional)
    if mutation:
        add_mutation_arguments(parser)
    if at:
        add_at_argument(parser)
    if page:
        add_page_arguments(parser)
    return parser


def record_handler(key: str, line: Callable[[RecordT], str],
                   call: Callable[[argparse.Namespace, Store], RecordT]) -> Handler:
    """Handler emitting the one record ``call`` returns, under ``key``.

    Move-style verbs (approve, start, close, ...) differ only in the
    store call they make; the emission is the area's record line.
    """

    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        record = call(args, store)
        return emit_record(args, key, record, line(record), out)

    return handler


def list_handler(key: str,
                 fetch: Callable[[argparse.Namespace, Store], Sequence[RecordT]],
                 line: Callable[[RecordT], str], empty_text: str) -> Handler:
    """Handler listing the records ``fetch`` returns, one line each."""

    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        return emit_records(args, key, fetch(args, store), line, empty_text, out=out)

    return handler


SummaryT = TypeVar("SummaryT")


def summary_handler(fetch: Callable[[argparse.Namespace, Store], SummaryT],
                    payload: Callable[[SummaryT], dict[str, object]],
                    text: Callable[[SummaryT], str],
                    ok: Callable[[SummaryT], bool]) -> Handler:
    """Handler judging one summary: payload, line, and exit verdict."""

    def handler(args: argparse.Namespace, store: Store, out: TextIO) -> int:
        summary = fetch(args, store)
        return emit_verdict(args, payload(summary), text(summary), out, ok=ok(summary))

    return handler
