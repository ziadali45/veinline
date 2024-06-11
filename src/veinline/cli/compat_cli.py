"""Compatibility questions: pure domain answers, no database needed."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup, ComponentType, compatible, compatible_donor_groups
from veinline.cli.common import emit

if TYPE_CHECKING:
    from veinline.store import Store

COMMAND = "compat"
NEEDS_DB = False


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    compat = sub.add_parser(COMMAND, help="blood compatibility questions")
    compat_sub = compat.add_subparsers(dest="compat_command", required=True)
    check = compat_sub.add_parser("check", help="can this donor supply this recipient?")
    check.add_argument("--donor", required=True, help="donor blood group, for example O-")
    check.add_argument("--recipient", required=True, help="recipient blood group")
    check.add_argument("--component", required=True, help="component type, for example red_cells")
    donors_for = compat_sub.add_parser("donors-for", help="groups that may supply a recipient")
    donors_for.add_argument("--recipient", required=True, help="recipient blood group")
    donors_for.add_argument("--component", required=True, help="component type")


def run(args: argparse.Namespace, _store: Store | None, out: TextIO) -> int:
    recipient = BloodGroup.parse(args.recipient)
    component = ComponentType.parse(args.component)
    if args.compat_command == "check":
        donor = BloodGroup.parse(args.donor)
        answer = compatible(donor, recipient, component)
        payload: dict[str, object] = {
            "donor": donor.value,
            "recipient": recipient.value,
            "component": component.value,
            "compatible": answer,
        }
        verdict = "compatible" if answer else "not compatible"
        emit(
            args,
            payload,
            text=f"{donor.value} {component.value} for {recipient.value}: {verdict}",
            out=out,
        )
        return 0 if answer else 1
    groups = compatible_donor_groups(recipient, component)
    emit(
        args,
        {
            "recipient": recipient.value,
            "component": component.value,
            "donor_groups": [group.value for group in groups],
        },
        text=", ".join(group.value for group in groups),
        out=out,
    )
    return 0
