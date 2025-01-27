"""Factories for consumables and equipment tests."""

from __future__ import annotations

from datetime import date, datetime, timezone

from veinline.consumables import ConsumableItemType, LotStatus, ReagentLot, StorageBand

RECEIVED = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


def make_lot(lot_id: str = "LOT-1", *, item_type: ConsumableItemType = ConsumableItemType.BAG,
             lot_number: str = "BAG-2026-114", expiry_date: date = date(2027, 6, 30),
             quantity: int = 40, storage_band: StorageBand = StorageBand.AMBIENT,
             received_at: datetime = RECEIVED,
             status: LotStatus = LotStatus.IN_STOCK) -> ReagentLot:
    return ReagentLot(lot_id=lot_id, item_type=item_type, lot_number=lot_number,
                      expiry_date=expiry_date, quantity=quantity, storage_band=storage_band,
                      received_at=received_at, status=status)


