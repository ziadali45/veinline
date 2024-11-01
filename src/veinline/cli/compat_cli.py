"""Compatibility questions: pure domain answers, no database needed."""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline.blood import BloodGroup, ComponentType, compatible, compatible_donor_groups
from veinline.cli.common import PureArea, SubParsers, emit


def register(sub: SubParsers) -> None:
    compat = sub.add_parser("compat", help="blood compatibility questions")
    compat_sub = compat.add_subparsers(dest="compat_command", required=True)
    check = compat_sub.add_parser("check", help="can this donor supply this recipient?")
    check.add_argument("--donor", required=True, help="donor blood group, for example O-")
    donors_for = compat_sub.add_parser("donors-for", help="groups that may supply a recipient")
    component_help = "component type, for example red_cells"
    for parser in (check, donors_for):
        parser.add_argument("--recipient", required=True, help="recipient blood group")
        parser.add_argument("--component", required=True, help=component_help)


def run(args: argparse.Namespace, out: TextIO) -> int:
    recipient = BloodGroup.parse(args.recipient)
    component = ComponentType.parse(args.component)
    if args.compat_command == "check":
        donor = BloodGroup.parse(args.donor)
        answer = compatible(donor, recipient, component)
        payload: dict[str, object] = {"donor": donor.value, "recipient": recipient.value,
                                      "compatible": answer, "component": component.value}
        verdict = "compatible" if answer else "not compatible"
        check_text = f"{donor.value} {component.value} for {recipient.value}: {verdict}"
        emit(args, payload, check_text, out)
        return 0 if answer else 1
    groups = compatible_donor_groups(recipient, component)
    groups_payload: dict[str, object] = {"recipient": recipient.value,
                                         "component": component.value,
                                         "donor_groups": [group.value for group in groups]}
    emit(args, groups_payload, ", ".join(group.value for group in groups), out)
    return 0


AREA = PureArea("compat", register, run)
