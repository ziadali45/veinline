"""Cord blood / stem cell registry commands.

Search is the centre of the area: it answers with the ranked
candidates and their exact grade and dose, exiting 1 with the full
payload when no unit is adequate, so a coordinator can script the
follow-up (widen the floor, ask another bank) from the same output
that told them the answer was no. Reservation re-checks adequacy in
the store, so the CLI flags for a hold repeat the recipient typing
and weight the search used.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, TextIO

from veinline.blood import BloodGroup
from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    area_run,
    emit,
    emit_listing,
    log,
    moment_or_now,
    page_kwargs,
    parse_or_none,
)
from veinline.records import render_values
from veinline.stemcell import (
    CordUnit,
    CordUnitStatus,
    ProcessingStatus,
    parse_hla_typing,
)
from veinline.stemcell_store import StemcellStore

if TYPE_CHECKING:
    from veinline.store import Store


def _unit_payload(unit: CordUnit) -> dict[str, object]:
    payload = render_values(unit)
    payload["hla"] = {"a": list(unit.hla.a), "b": list(unit.hla.b), "dr": list(unit.hla.dr)}
    payload["searchable"] = unit.searchable
    return payload


def _unit_line(unit: CordUnit) -> str:
    where = f"{unit.cryo_tank}/{unit.cryo_position}" if unit.cryo_tank else "-"
    return (f"{unit.unit_id}\t{unit.blood_group.value}\t{unit.status.value}/"
            f"{unit.processing_status.value}\t{unit.volume_ml} ml\t"
            f"TNC {unit.total_nucleated_cells}\tCD34 {unit.cd34_cells}\t{where}\t"
            f"{unit.hla.describe()}")


def _add_hla_arguments(parser: argparse.ArgumentParser) -> None:
    """Recipient/unit HLA flags, spelled once for add, search, reserve."""
    parser.add_argument("--hla-a", required=True, help="two HLA-A alleles, e.g. 02:01,03:01")
    parser.add_argument("--hla-b", required=True, help="two HLA-B alleles, e.g. 07:02,44:02")
    parser.add_argument("--hla-dr", required=True,
                        help="two HLA-DRB1 alleles, e.g. 04:01,15:01")


def register(sub: SubParsers) -> None:
    stemcell = sub.add_parser("stemcell", help="cord blood / stem cell registry")
    stemcell_sub = stemcell.add_subparsers(dest="stemcell_command", required=True)
    add = stemcell_sub.add_parser("unit-add", help="bank one collected cord unit")
    add.add_argument("--id", required=True, dest="unit_id")
    add.add_argument("--collected-at", default=None, help="ISO datetime; default now")
    add.add_argument("--collection-site", required=True)
    add.add_argument("--volume-ml", type=int, required=True)
    add.add_argument("--tnc", type=int, required=True,
                     help="total nucleated cell count, whole cells")
    add.add_argument("--cd34", type=int, required=True, help="CD34+ cell count, whole cells")
    _add_hla_arguments(add)
    add.add_argument("--blood-group", required=True, help="ABO/Rh, e.g. O+")
    add.add_argument("--processing-status", default="cryopreserved",
                     help="collected, volume_reduced, cryopreserved, quarantined")
    add.add_argument("--cryo-tank", default=None)
    add.add_argument("--cryo-position", default=None)
    add_notes_argument(add)
    units = stemcell_sub.add_parser("units", help="list banked cord units")
    units.add_argument("--status", default=None, help="available, reserved, discarded")
    units.add_argument("--processing-status", default=None)
    units.add_argument("--blood-group", default=None)
    units.add_argument("--cryo-tank", default=None)
    add_page_arguments(units)


def _run_unit_add(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    typing = parse_hla_typing(args.hla_a, args.hla_b, args.hla_dr)
    unit = StemcellStore(store).add_unit(CordUnit(
        unit_id=args.unit_id, collected_at=moment_or_now(args.collected_at, "collected-at"),
        collection_site=args.collection_site, volume_ml=args.volume_ml,
        total_nucleated_cells=args.tnc, cd34_cells=args.cd34,
        hla_a_one=typing.a[0], hla_a_two=typing.a[1], hla_b_one=typing.b[0],
        hla_b_two=typing.b[1], hla_dr_one=typing.dr[0], hla_dr_two=typing.dr[1],
        blood_group=BloodGroup.parse(args.blood_group),
        processing_status=ProcessingStatus.parse(args.processing_status),
        cryo_tank=args.cryo_tank, cryo_position=args.cryo_position, notes=args.notes),
        actor=args.actor)
    log.info("stemcell.unit_added", unit_id=unit.unit_id, actor=args.actor)
    emit(args, {"unit": _unit_payload(unit)}, f"banked {_unit_line(unit)}", out)
    return 0


def _run_units(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    units = StemcellStore(store).list_units(
        status=parse_or_none(CordUnitStatus, args.status),
        processing_status=parse_or_none(ProcessingStatus, args.processing_status),
        blood_group=parse_or_none(BloodGroup, args.blood_group),
        cryo_tank=args.cryo_tank, **page_kwargs(args))
    entries = [_unit_payload(unit) for unit in units]
    lines = [_unit_line(unit) for unit in units]
    emit_listing(args, "units", entries, lines, "no cord units", out=out)
    return 0


AREA = DbArea("stemcell", register,
              area_run({"unit-add": _run_unit_add, "units": _run_units}, "stemcell_command"))
