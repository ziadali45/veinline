"""Donation reporting: per-donor history and collection totals."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from veinline.donation_store import DonationStore
from veinline.donations import DonationStatus, DonationType
from veinline.failures import reject
from veinline.repository import sum_by
from veinline.store import Store
from veinline.timeutil import stored_datetime


@dataclass(frozen=True)
class DonorHistory:
    donor_id: str
    total_donations: int
    by_type: dict[str, int]
    by_status: dict[str, int]
    total_volume_ml: int
    last_donation_at: datetime | None
    last_whole_blood_on: date | None
    last_platelet_on: date | None


def donor_history(store: Store, donor_id: str) -> DonorHistory:
    store.get_donor(donor_id)
    grouped = store.query(
        "SELECT donation_type, status, COUNT(*) AS n, SUM(volume_ml) AS volume,"
        " MAX(collected_at) AS latest FROM donations WHERE donor_id = ?"
        " GROUP BY donation_type, status",
        (donor_id,),
    )
    by_type = sum_by(grouped, "donation_type")
    by_status = sum_by(grouped, "status")
    total_volume = sum(int(row["volume"]) for row in grouped)
    latest = max((stored_datetime(str(row["latest"])) for row in grouped), default=None)
    facts = DonationStore(store).history_facts(donor_id, date.max)
    return DonorHistory(
        donor_id,
        sum(by_type.values()),
        by_type,
        by_status,
        total_volume,
        latest,
        facts.last_whole_blood_on,
        facts.last_platelet_on,
    )


@dataclass(frozen=True)
class CollectionTotal:
    donation_type: DonationType
    status: DonationStatus
    donations: int
    volume_ml: int


def collection_totals(
    store: Store,
    date_from: date,
    date_to: date,
    donation_type: DonationType | None = None,
    status: DonationStatus | None = None,
) -> tuple[CollectionTotal, ...]:
    if date_to < date_from:
        reject("date_to must not be before date_from", "bad_date_range")
    params: list[object] = [date_from.isoformat(), date_to.isoformat()]
    conditions = ["substr(collected_at, 1, 10) BETWEEN ? AND ?"]
    if donation_type is not None:
        conditions.append("donation_type = ?")
        params.append(donation_type.value)
    if status is not None:
        conditions.append("status = ?")
        params.append(status.value)
    rows = store.query(
        "SELECT donation_type, status, COUNT(*) AS n, SUM(volume_ml) AS volume FROM donations"
        f" WHERE {' AND '.join(conditions)}"
        " GROUP BY donation_type, status ORDER BY donation_type, status",
        tuple(params),
    )
    return tuple(
        CollectionTotal(
            DonationType.parse(str(row["donation_type"])),
            DonationStatus.parse(str(row["status"])),
            int(row["n"]),
            int(row["volume"]),
        )
        for row in rows
    )
