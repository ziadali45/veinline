"""Operator registry commands: add, list, deactivate.

Registering the first operator (who must be an admin) turns role
enforcement on for every mutating command; see ``veinline.roles``.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.cli import common as cli
from veinline.roles import Operator, OperatorStore, Role
from veinline.store import Store


def _line(operator: Operator) -> str:
    state = "active" if operator.active else "inactive"
    return f"{operator.actor}\t{operator.role.value}\t{state}"


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "operator", "operator registry and roles")
    add = commands.add_parser("add", help="register an operator (first must be admin)")
    add.add_argument("--actor-name", required=True, help="audit actor name being registered")
    add.add_argument("--role", required=True, help="admin, operator, or viewer")
    listing = commands.add_parser("list", help="list registered operators")
    cli.add_page_arguments(listing)
    deactivate = commands.add_parser("deactivate", help="deactivate an operator")
    deactivate.add_argument("actor_name")


def _emit_operator(args: argparse.Namespace, operator: Operator, out: TextIO) -> int:
    return cli.emit_record(args, "operator", operator, _line(operator), out)


def _add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    created = OperatorStore(store).add_operator(
        Operator(args.actor_name, Role.parse(args.role)), actor=args.actor)
    return _emit_operator(args, created, out)


def _list(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    operators = OperatorStore(store).list_operators(limit=args.limit, offset=args.offset)
    return cli.emit_records(args, "operators", operators, _line, "no operators registered", out=out)


def _deactivate(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    changed = OperatorStore(store).deactivate_operator(args.actor_name, actor=args.actor)
    return _emit_operator(args, changed, out)


_HANDLERS = {"add": _add, "list": _list, "deactivate": _deactivate}

AREA = cli.DbArea("operator", register, cli.area_run(_HANDLERS, "operator_command"))
