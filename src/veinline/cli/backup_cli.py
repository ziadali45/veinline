"""Backup commands: create, verify, restore.

Create and restore are admin mutations (enforced by the dispatcher
once an operator registry exists); verify is a read and answers
exit 1 with the problem list when the backup should not be trusted.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TextIO

from veinline.backup import (
    BackupReport,
    create_backup,
    restore_backup,
    same_path,
    verify_backup,
)
from veinline.cli.common import DbArea, SubParsers, area_run, emit, log
from veinline.records import render_values
from veinline.store import Store


def register(sub: SubParsers) -> None:
    backup = sub.add_parser("backup", help="database backup, verification, and restore")
    commands = backup.add_subparsers(dest="backup_command", required=True)
    create = commands.add_parser("create", help="create a consistent backup with manifest")
    create.add_argument("path", help="backup file to write")
    create.add_argument("--force", action="store_true", help="replace an existing backup")
    verify = commands.add_parser("verify", help="verify a backup and its manifest")
    verify.add_argument("path", help="backup file to check")
    restore = commands.add_parser("restore", help="restore a verified backup")
    restore.add_argument("path", help="backup file to restore from")
    restore.add_argument("--to", required=True, help="database file to restore onto")
    restore.add_argument("--force", action="store_true", help="replace an existing database")


def _emit_report(args: argparse.Namespace, report: BackupReport, out: TextIO) -> int:
    rows = sum(report.table_counts.values())
    state = "ok" if report.ok else "FAILED"
    lines = [f"{report.path}\t{state}\tschema {report.schema_version}\t{rows} rows"]
    lines.extend(f"problem: {problem}" for problem in report.problems)
    emit(args, {"backup": render_values(report)}, "\n".join(lines), out)
    return 0 if report.ok else 1


def _create(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    report = create_backup(store, Path(args.path), actor=args.actor, force=args.force)
    log.info("backup.created", path=report.path, actor=args.actor)
    return _emit_report(args, report, out)


def _verify(args: argparse.Namespace, _store: Store, out: TextIO) -> int:
    return _emit_report(args, verify_backup(Path(args.path)), out)


def _restore(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    target = Path(args.to)
    if same_path(target, store.path):
        # Restoring onto the open database: close it first so the
        # atomic replace is not fighting a live WAL connection.
        # Permission was already checked by the dispatcher.
        store.close()
    report = restore_backup(Path(args.path), target, actor=args.actor, force=args.force)
    log.info("backup.restored", path=args.path, target=str(target), actor=args.actor)
    return _emit_report(args, report, out)


_HANDLERS = {"create": _create, "verify": _verify, "restore": _restore}

AREA = DbArea("backup", register, area_run(_HANDLERS, "backup_command"))
