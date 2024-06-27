"""Donation release: panel re-evaluation and unit cascade.

Release re-reads the panel inside the transaction, so a result
recorded concurrently cannot slip a donation past a blocking reason.
Only the donation's own quarantined, unexpired units move to
available; pooled units (donation_id null, parents possibly spanning
donations) are never auto-released here, because pool release must
check every parent donation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.donation_rows import donation_snapshot, refuse_finished_donation, set_donation_status
from veinline.errors import ConflictError
from veinline.release_rules import ReleaseEvaluation
from veinline.store import Store, require_actor
from veinline.testing_store import TestingStore
from veinline.timeutil import format_datetime, stored_datetime, utc_now


@dataclass(frozen=True)
class ReleaseOutcome:
    donation_id: str
    units_released: tuple[str, ...]
    units_held_expired: tuple[str, ...]
    evaluation: ReleaseEvaluation


def release_donation(
    store: Store, donation_id: str, *, actor: str, released_at: datetime | None = None
) -> ReleaseOutcome:
    """Release a donation and its quarantined unexpired units.

    Units already available, pooled, split, discarded, or expired
    are not touched, and quarantined units past their expiry at
    release time stay quarantined and are reported as held.
    """
    actor = require_actor(actor)
    moment = released_at or utc_now()
    format_datetime(moment)
    with store.transaction():
        donation = donation_snapshot(store, donation_id)
        refuse_finished_donation(donation)
        panel = TestingStore(store).panel_status(donation_id)
        if not panel.evaluation.releasable:
            reasons = ", ".join(
                f"{reason.code}:{reason.test_code.value if reason.test_code else '-'}"
                for reason in panel.evaluation.blocking
            )
            raise ConflictError(
                f"donation {donation_id} cannot be released: {reasons}", code="release_blocked"
            )
        set_donation_status(store, donation_id, "released")
        store.audit(actor, "donation.released", "donation", donation_id, "panel_complete")
        released, held = _release_units(store, donation_id, actor, moment)
        return ReleaseOutcome(donation_id, released, held, panel.evaluation)


def _release_units(
    store: Store, donation_id: str, actor: str, moment: datetime
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    rows = store.query(
        "SELECT unit_id, expires_at FROM component_units"
        " WHERE donation_id = ? AND status = 'quarantined' ORDER BY unit_id",
        (donation_id,),
    )
    released: list[str] = []
    held: list[str] = []
    for row in rows:
        unit_id = str(row["unit_id"])
        if stored_datetime(str(row["expires_at"])) <= moment:
            held.append(unit_id)
            continue
        store.execute(
            "UPDATE component_units SET status = 'available' WHERE unit_id = ?", (unit_id,)
        )
        store.audit(actor, "component.available", "component_unit", unit_id, "donation_released")
        released.append(unit_id)
    return tuple(released), tuple(held)
