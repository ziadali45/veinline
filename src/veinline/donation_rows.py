"""Donation row access shared by the testing repositories.

The donations area owns creating donations; testing only reads the
facts it needs (donor, type, status, labelled group, collection time)
and moves status between collected, quarantined, released, and
discarded. Keeping that row shape in one place means the eventual
donations repository can replace it without touching test logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.blood import BloodGroup
from veinline.errors import ConflictError, NotFoundError
from veinline.store import Store
from veinline.timeutil import stored_datetime


@dataclass(frozen=True)
class DonationSnapshot:
    donation_id: str
    donor_id: str
    donation_type: str
    status: str
    blood_group: BloodGroup
    collected_at: datetime


def donation_snapshot(store: Store, donation_id: str) -> DonationSnapshot:
    row = store.query_one(
        "SELECT donation_id, donor_id, donation_type, status, blood_group,"
        " collected_at FROM donations WHERE donation_id = ?",
        (donation_id,),
    )
    if row is None:
        raise NotFoundError(f"donation {donation_id} not found", code="donation_not_found")
    return DonationSnapshot(
        donation_id=str(row["donation_id"]),
        donor_id=str(row["donor_id"]),
        donation_type=str(row["donation_type"]),
        status=str(row["status"]),
        blood_group=BloodGroup.parse(str(row["blood_group"])),
        collected_at=stored_datetime(str(row["collected_at"])),
    )


def set_donation_status(store: Store, donation_id: str, status: str) -> None:
    store.execute("UPDATE donations SET status = ? WHERE donation_id = ?", (status, donation_id))


def refuse_finished_donation(donation: DonationSnapshot) -> None:
    """Released and discarded donations accept no further testing."""
    if donation.status == "released":
        raise ConflictError(
            f"donation {donation.donation_id} has already been released", code="already_released"
        )
    if donation.status == "discarded":
        raise ConflictError(
            f"donation {donation.donation_id} has been discarded", code="donation_discarded"
        )


def discard_donation_units(
    store: Store, donation_id: str, reason: str, actor: str
) -> tuple[str, ...]:
    """Discard a donation's quarantined/available units, audited per unit.

    Pooled, split, expired, and already discarded units are untouched:
    they are no longer issuable stock of this donation.
    """
    rows = store.query(
        "SELECT unit_id FROM component_units WHERE donation_id = ?"
        " AND status IN ('quarantined', 'available') ORDER BY unit_id",
        (donation_id,),
    )
    unit_ids = tuple(str(row["unit_id"]) for row in rows)
    for unit_id in unit_ids:
        store.execute(
            "UPDATE component_units SET status = 'discarded', discard_reason = ? WHERE unit_id = ?",
            (reason, unit_id),
        )
        store.audit(actor, "component.discarded", "component_unit", unit_id, reason)
    return unit_ids
