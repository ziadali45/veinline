"""Consumables and equipment commands.

Low stock and overdue equipment are partial answers, not failures:
the report prints in full and exits 1 while anything is short or
late, so a scheduled check can alert on the exit code alone. An
issue that only expired lots could cover is refused with exit 1;
unusable input is exit 2.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import TextIO

from veinline.cli.common import (
    DbArea,
    SubParsers,
    add_at_argument,
    add_page_arguments,
    area_run,
    at_moment,
    emit,
    emit_listing,
    emit_record,
    log,
    moment_or_now,
)
from veinline.consumable_store import ConsumableStore
from veinline.consumables import (
    ConsumableItemType,
    LotStatus,
    LowStockLine,
    ReagentLot,
    StockMovement,
    StorageBand,
)
from veinline.equipment import (
    CheckKind,
    CheckOutcome,
    Equipment,
    EquipmentKind,
    EquipmentStatus,
    OverdueEquipment,
)
from veinline.equipment_store import EquipmentStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none, utc_now


def _lot_line(lot: ReagentLot, on: date) -> str:
    return (f"{lot.lot_id}\t{lot.item_type.value}\t{lot.lot_number}\t{lot.quantity}"
            f"\t{lot.storage_band.value}\t{lot.effective_status(on).value}"
            f"\texpires {lot.expiry_date.isoformat()}")


def _movement_line(movement: StockMovement) -> str:
    session = f"\tsession {movement.session_id}" if movement.session_id else ""
    reason = f"\t{movement.reason}" if movement.reason else ""
    return (f"{movement.movement_id}\t{movement.lot_id}\t{movement.kind.value}"
            f"\t{movement.quantity_delta:+d}{session}{reason}")


def _on_date(args: argparse.Namespace) -> date:
    """The ``--on`` as-of date of a report, defaulting to today (UTC)."""
    return parse_date_or_none(args.on, "on") or utc_now().date()


def _register_consumables(commands: SubParsers) -> None:
    receive = commands.add_parser("receive", help="book a consumable delivery in by lot")
    receive.add_argument("--id", required=True, help="unique lot identifier")
    receive.add_argument("--item-type", required=True,
                         help="antisera, screening_kit, bag, filter, or other")
    receive.add_argument("--lot-number", required=True, help="manufacturer lot number")
    receive.add_argument("--expiry", required=True, help="expiry date, YYYY-MM-DD")
    receive.add_argument("--quantity", type=int, required=True, help="units received")
    receive.add_argument("--storage-band", required=True, help="ambient, refrigerated, frozen")
    receive.add_argument("--quarantined", action="store_true",
                         help="hold the lot pending quality checks")
    receive.add_argument("--par-level", type=int, default=None,
                         help="also set the item type's par (reorder) level")
    receive.add_argument("--reason", default="", help="delivery reference, e.g. note number")
    add_at_argument(receive)
    lots = commands.add_parser("lots", help="list reagent lots, earliest expiry first")
    lots.add_argument("--item-type", default=None)
    lots.add_argument("--status", default=None,
                      help="in_stock, quarantined, exhausted, or expired")
    lots.add_argument("--on", default=None, help="as-of date for expiry, YYYY-MM-DD")
    add_page_arguments(lots)
    issue = commands.add_parser("issue", help="issue consumables FEFO to a session")
    issue.add_argument("--item-type", required=True)
    issue.add_argument("--quantity", type=int, required=True)
    issue.add_argument("--session", required=True, help="collection session supplied")
    issue.add_argument("--reason", default="")
    add_at_argument(issue)
    waste = commands.add_parser("waste", help="write lot stock off with a reason")
    waste.add_argument("lot_id")
    waste.add_argument("--quantity", type=int, required=True)
    waste.add_argument("--reason", required=True, help="why the stock is written off")
    add_at_argument(waste)
    adjust = commands.add_parser("adjust", help="stocktake correction to a lot")
    adjust.add_argument("lot_id")
    adjust.add_argument("--delta", type=int, required=True, help="signed correction")
    adjust.add_argument("--reason", required=True, help="why the count changes")
    add_at_argument(adjust)
    low_stock = commands.add_parser("low-stock", help="issuable stock against par levels")
    low_stock.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")


def register_consumables(sub: SubParsers) -> None:
    consumables = sub.add_parser("consumables", help="reagent lots, FEFO issue, par levels")
    _register_consumables(consumables.add_subparsers(dest="consumables_command", required=True))


def _receive(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    lot = ReagentLot(
        lot_id=args.id, item_type=ConsumableItemType.parse(args.item_type),
        lot_number=args.lot_number, expiry_date=parse_date(args.expiry, "expiry"),
        quantity=args.quantity, storage_band=StorageBand.parse(args.storage_band),
        received_at=moment_or_now(args.at, "at"),
        status=LotStatus.QUARANTINED if args.quarantined else LotStatus.IN_STOCK)
    received = ConsumableStore(store).receive_lot(
        lot, actor=args.actor, par_level=args.par_level, reason=args.reason)
    log.info("consumables.received", lot_id=received.lot_id, actor=args.actor)
    emit_record(args, "lot", received, _lot_line(received, received.received_at.date()), out)
    return 0


def _lots(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    lots = ConsumableStore(store).list_lots(
        item_type=ConsumableItemType.parse(args.item_type) if args.item_type else None,
        status=LotStatus.parse(args.status) if args.status else None,
        limit=args.limit, offset=args.offset)
    entries = [render_values(lot, effective_status=lot.effective_status(on).value)
               for lot in lots]
    emit_listing(args, "lots", entries, [_lot_line(lot, on) for lot in lots],
                 "no reagent lots found", out=out)
    return 0


def _issue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    movements = ConsumableStore(store).issue_to_session(
        ConsumableItemType.parse(args.item_type), args.quantity, args.session,
        actor=args.actor, at=at_moment(args), reason=args.reason)
    log.info("consumables.issued", session_id=args.session, actor=args.actor)
    emit_listing(args, "movements", [render_values(movement) for movement in movements],
                 [_movement_line(movement) for movement in movements],
                 "nothing issued", out=out)
    return 0


def _waste_or_adjust(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    consumables = ConsumableStore(store)
    if args.consumables_command == "waste":
        movement = consumables.waste_lot(args.lot_id, args.quantity, actor=args.actor,
                                         at=at_moment(args), reason=args.reason)
    else:
        movement = consumables.adjust_lot(args.lot_id, args.delta, actor=args.actor,
                                          at=at_moment(args), reason=args.reason)
    lot = consumables.get_lot(args.lot_id)
    payload: dict[str, object] = {"movement": render_values(movement),
                                  "lot": render_values(lot)}
    emit(args, payload, _movement_line(movement), out)
    return 0


def _low_stock_line(line: LowStockLine) -> str:
    state = f"LOW deficit {line.deficit}" if line.is_low else "ok"
    return (f"{line.item_type.value}\tavailable {line.available}\tpar {line.par_level}"
            f"\t{state}")


def _low_stock(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    lines = ConsumableStore(store).low_stock_report(on)
    low = [line for line in lines if line.is_low]
    payload: dict[str, object] = {
        "on": on.isoformat(), "count": len(lines), "low_count": len(low),
        "items": [render_values(line, deficit=line.deficit, is_low=line.is_low)
                  for line in lines]}
    emit(args, payload, "\n".join(_low_stock_line(line) for line in lines)
         or "no par levels set", out)
    return 1 if low else 0


_CONSUMABLE_HANDLERS = {"receive": _receive, "lots": _lots, "issue": _issue,
                        "waste": _waste_or_adjust, "adjust": _waste_or_adjust,
                        "low-stock": _low_stock}

def _equipment_line(item: Equipment) -> str:
    calibration = item.calibration_due.isoformat() if item.calibration_due else "-"
    return (f"{item.equipment_id}\t{item.kind.value}\t{item.serial_number}\t{item.location}"
            f"\t{item.status.value}\tcalibration due {calibration}"
            f"\tmaintenance due {item.maintenance_due.isoformat()}")


def _register_equipment(commands: SubParsers) -> None:
    add = commands.add_parser("add", help="register an equipment asset")
    add.add_argument("--id", required=True, help="unique equipment identifier")
    add.add_argument("--kind", required=True,
                     help="centrifuge, fridge, freezer, analyser, or other")
    add.add_argument("--serial", required=True, help="manufacturer serial number")
    add.add_argument("--location", required=True, help="where the asset lives")
    add.add_argument("--calibration-due", default=None,
                     help="calibration due date, YYYY-MM-DD (centrifuge/analyser)")
    add.add_argument("--maintenance-due", required=True, help="maintenance due, YYYY-MM-DD")
    add.add_argument("--status", default="in_service", help="in_service or maintenance")
    listing = commands.add_parser("list", help="list equipment by maintenance due date")
    listing.add_argument("--kind", default=None)
    listing.add_argument("--status", default=None, help="in_service, maintenance, or retired")
    add_page_arguments(listing)
    for verb, kind in (("calibrate", "calibration"), ("maintain", "maintenance")):
        check = commands.add_parser(verb, help=f"record a {kind} visit and its outcome")
        check.add_argument("equipment_id")
        check.add_argument("--outcome", required=True, help="pass or fail")
        check.add_argument("--next-due", required=True, help="next due date, YYYY-MM-DD")
        check.add_argument("--notes", default="")
        add_at_argument(check)
    overdue = commands.add_parser("overdue", help="equipment past a calibration/maintenance due")
    overdue.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default: today)")


def register_equipment(sub: SubParsers) -> None:
    equipment = sub.add_parser("equipment", help="asset register, calibration, maintenance")
    _register_equipment(equipment.add_subparsers(dest="equipment_command", required=True))


def _add_equipment(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    item = Equipment(
        equipment_id=args.id, kind=EquipmentKind.parse(args.kind), serial_number=args.serial,
        location=args.location,
        calibration_due=parse_date_or_none(args.calibration_due, "calibration-due"),
        maintenance_due=parse_date(args.maintenance_due, "maintenance-due"),
        status=EquipmentStatus.parse(args.status))
    added = EquipmentStore(store).add_equipment(item, actor=args.actor)
    log.info("equipment.added", equipment_id=added.equipment_id, actor=args.actor)
    emit_record(args, "equipment", added, _equipment_line(added), out)
    return 0


def _list_equipment(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    items = EquipmentStore(store).list_equipment(
        kind=EquipmentKind.parse(args.kind) if args.kind else None,
        status=EquipmentStatus.parse(args.status) if args.status else None,
        limit=args.limit, offset=args.offset)
    emit_listing(args, "equipment", [render_values(item) for item in items],
                 [_equipment_line(item) for item in items], "no equipment found", out=out)
    return 0


def _record_check(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    kind = (CheckKind.CALIBRATION if args.equipment_command == "calibrate"
            else CheckKind.MAINTENANCE)
    equipment = EquipmentStore(store)
    check = equipment.record_check(
        args.equipment_id, kind, CheckOutcome.parse(args.outcome),
        parse_date(args.next_due, "next-due"), actor=args.actor, at=at_moment(args),
        notes=args.notes)
    item = equipment.get_equipment(args.equipment_id)
    log.info("equipment.checked", equipment_id=item.equipment_id, outcome=check.outcome.value,
             actor=args.actor)
    payload: dict[str, object] = {"check": render_values(check),
                                  "equipment": render_values(item)}
    text = (f"{check.check_id}\t{item.equipment_id}\t{kind.value}\t{check.outcome.value}"
            f"\tstatus {item.status.value}\tnext due {check.next_due.isoformat()}")
    emit(args, payload, text, out)
    return 0


def _overdue_line(entry: OverdueEquipment) -> str:
    kinds = ", ".join(kind.value for kind in entry.overdue_kinds)
    return f"{_equipment_line(entry.equipment)}\toverdue {kinds} by {entry.days_overdue} days"


def _overdue(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    on = _on_date(args)
    report = EquipmentStore(store).overdue(on)
    entries = [render_values(entry.equipment,
                             overdue_kinds=[kind.value for kind in entry.overdue_kinds],
                             days_overdue=entry.days_overdue) for entry in report]
    payload: dict[str, object] = {"on": on.isoformat(), "count": len(report),
                                  "equipment": entries}
    emit(args, payload, "\n".join(_overdue_line(entry) for entry in report)
         or f"no equipment overdue on {on.isoformat()}", out)
    return 1 if report else 0


_EQUIPMENT_HANDLERS = {"add": _add_equipment, "list": _list_equipment,
                       "calibrate": _record_check, "maintain": _record_check,
                       "overdue": _overdue}

AREAS = (DbArea("consumables", register_consumables,
                area_run(_CONSUMABLE_HANDLERS, "consumables_command")),
         DbArea("equipment", register_equipment,
                area_run(_EQUIPMENT_HANDLERS, "equipment_command")))
