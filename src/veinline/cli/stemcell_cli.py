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
    add_mutation_arguments,
    add_notes_argument,
    add_page_arguments,
    area_run,
    at_moment,
    emit,
    emit_listing,
    fraction_payload,
    log,
    moment_or_now,
    page_kwargs,
    parse_or_none,
)
from veinline.records import render_values
from veinline.stemcell import (
    CordUnit,
    CordUnitStatus,
    DiscardReason,
    ProcessingStatus,
    UnitMatch,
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


def _add_recipient_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--weight-kg", type=float, required=True,
                        help="recipient weight for cell dose per kilogram")
    parser.add_argument("--min-match", type=int, default=4,
                        help="minimum HLA alleles matched of 6 (4, 5, or 6)")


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
    search = stemcell_sub.add_parser(
        "search", help="search units for a recipient (exit 1 when none adequate)")
    _add_hla_arguments(search)
    _add_recipient_arguments(search)
    search.add_argument("--blood-group", default=None, help="exact ABO/Rh filter")
    add_page_arguments(search)
    reserve = stemcell_sub.add_parser("reserve", help="hold an adequate unit for a recipient")
    reserve.add_argument("unit_id")
    reserve.add_argument("--recipient", required=True, help="opaque recipient reference")
    _add_hla_arguments(reserve)
    _add_recipient_arguments(reserve)
    add_mutation_arguments(reserve)
    release = stemcell_sub.add_parser("release", help="return a reserved unit to the pool")
    release.add_argument("unit_id")
    add_mutation_arguments(release)
    discard = stemcell_sub.add_parser("discard", help="discard a unit for a closed reason")
    discard.add_argument("unit_id")
    discard.add_argument("--reason", required=True,
                         help="low_cell_count, insufficient_volume, contamination, "
                              "maternal_infectious_marker, haemolysis, clotted, "
                              "hla_typing_failure, consent_withdrawn, storage_failure, other")
    add_mutation_arguments(discard)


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



def _match_payload(match: UnitMatch) -> dict[str, object]:
    return {
        "unit": _unit_payload(match.unit), "adequate": match.adequate,
        "refusal_codes": list(match.refusal_codes),
        "grade": {"matched": match.grade.matched, "label": match.grade.label,
                  "by_locus": dict(match.grade.by_locus),
                  "mismatched_loci": list(match.grade.mismatched_loci)},
        "dose": {"tnc_per_kg": fraction_payload(match.dose.tnc_per_kg, decimal=True),
                 "cd34_per_kg": fraction_payload(match.dose.cd34_per_kg, decimal=True),
                 "adequate": match.dose.adequate,
                 "shortfalls": list(match.dose.shortfalls)},
    }


def _match_line(match: UnitMatch) -> str:
    verdict = "adequate" if match.adequate else "not adequate: " + ",".join(match.refusal_codes)
    return (f"{match.unit.unit_id}\t{match.grade.label}\t"
            f"TNC/kg {match.dose.tnc_per_kg}\tCD34/kg {match.dose.cd34_per_kg}\t{verdict}")


def _run_search(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    outcome = StemcellStore(store).search(
        parse_hla_typing(args.hla_a, args.hla_b, args.hla_dr), args.weight_kg,
        min_matched=args.min_match,
        blood_group=parse_or_none(BloodGroup, args.blood_group), **page_kwargs(args))
    payload: dict[str, object] = {
        "matches": [_match_payload(match) for match in outcome.matches],
        "count": len(outcome.matches), "considered": outcome.considered,
        "min_matched": outcome.min_matched, "adequate_count": outcome.adequate_count,
        "recipient_weight_kg": args.weight_kg}
    lines = [_match_line(match) for match in outcome.matches]
    if not outcome.has_adequate:
        lines.insert(0, f"no adequate cord unit at {outcome.min_matched}/6 or better "
                        f"for {args.weight_kg} kg ({outcome.considered} considered)")
    emit(args, payload, "\n".join(lines), out)
    # No adequate unit is a negative answer with the full payload of
    # near misses, not an error: exit 1, never 2.
    return 0 if outcome.has_adequate else 1


def _run_reserve(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    match = StemcellStore(store).reserve(
        args.unit_id, args.recipient,
        parse_hla_typing(args.hla_a, args.hla_b, args.hla_dr), args.weight_kg,
        actor=args.actor, at=at_moment(args), min_matched=args.min_match)
    log.info("stemcell.unit_reserved", unit_id=match.unit.unit_id, actor=args.actor)
    emit(args, {"match": _match_payload(match)},
         f"reserved {_match_line(match)} for {args.recipient}", out)
    return 0


def _run_release(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    unit = StemcellStore(store).release(args.unit_id, actor=args.actor,
                                        at=at_moment(args), reason=args.notes)
    emit(args, {"unit": _unit_payload(unit)}, f"released {_unit_line(unit)}", out)
    return 0


def _run_discard(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    unit = StemcellStore(store).discard(args.unit_id, DiscardReason.parse(args.reason),
                                        actor=args.actor, at=at_moment(args),
                                        notes=args.notes)
    emit(args, {"unit": _unit_payload(unit)},
         f"discarded {_unit_line(unit)}\t{args.reason}", out)
    return 0


AREA = DbArea("stemcell", register,
              area_run({"unit-add": _run_unit_add, "units": _run_units, "search": _run_search,
                   "reserve": _run_reserve, "release": _run_release,
                   "discard": _run_discard}, "stemcell_command"))
