"""Data portability commands: export and import registries.

Both are admin mutations: an export carries donor records out of the
database and an import writes registries into it. Import is
all-or-nothing; ``--dry-run`` validates and reports would-insert
counts without writing.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TextIO

from veinline.cli.common import DbArea, SubParsers, area_run, emit, log
from veinline.portability import ENTITIES, export_data, import_data
from veinline.records import render_values
from veinline.store import Store


def register(sub: SubParsers) -> None:
    data = sub.add_parser("data", help="export and import donor/hospital/location registries")
    commands = data.add_subparsers(dest="data_command", required=True)
    export = commands.add_parser("export", help="export registries as JSON lines")
    export.add_argument("path", help="export file to write")
    export.add_argument("--entity", action="append", default=[],
                        help=f"entity to export, repeatable: {', '.join(ENTITIES)}"
                             " (default: all)")
    export.add_argument("--force", action="store_true", help="replace an existing export")
    importing = commands.add_parser("import", help="import an export file, all-or-nothing")
    importing.add_argument("path", help="export file to import")
    importing.add_argument("--dry-run", action="store_true",
                           help="validate and report counts without writing")


def _counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{entity}={count}" for entity, count in counts.items())


def _emit_report(args: argparse.Namespace, key: str, report: object, text: str,
                 out: TextIO) -> int:
    emit(args, {key: render_values(report)}, text, out)
    return 0


def _export(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = export_data(store, Path(args.path), actor=args.actor,
                         entities=args.entity or ENTITIES, force=args.force)
    log.info("data.exported", path=report.path, actor=args.actor, total=report.total)
    return _emit_report(args, "export", report,
                        f"{report.path}\t{report.total} records\t"
                        f"{_counts_text(report.counts)}", out)


def _import(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = import_data(store, Path(args.path), actor=args.actor, dry_run=args.dry_run)
    log.info("data.imported", path=report.path, actor=args.actor,
             total=report.total, dry_run=report.dry_run)
    verb = "would import" if report.dry_run else "imported"
    return _emit_report(args, "import", report,
                        f"{verb} {report.total} records from {report.path}\t"
                        f"{_counts_text(report.counts)}", out)


_HANDLERS = {"export": _export, "import": _import}

AREA = DbArea("data", register, area_run(_HANDLERS, "data_command"))
