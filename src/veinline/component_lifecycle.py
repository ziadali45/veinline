"""Component lifecycle repository: processing, discard, expiry, release.

Release is guarded on the source donation: a unit may move from
quarantined to available only when its donation (for a pool, every
parent donation) has status ``released``. The testing area drives
donation release; preparation only enforces the guard.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from veinline.component_records import ANCESTOR_CTE, ComponentRepository
from veinline.components import (
    ComponentStatus,
    ComponentUnit,
    DiscardReason,
    ProcessingAction,
    apply_processing,
    validate_discard,
)
from veinline.donations import DonationStatus
from veinline.failures import block
from veinline.timeutil import format_datetime

# Stamp column per action; a closed enum mapping, never operator input.
_STAMP_COLUMNS: dict[ProcessingAction, str] = {
    ProcessingAction.IRRADIATE: "irradiated_at",
    ProcessingAction.WASH: "washed_at",
    ProcessingAction.FREEZE: "frozen_at",
    ProcessingAction.THAW: "thawed_at",
}


class ComponentLifecycle(ComponentRepository):
    """Post-preparation writes against one Veinline database."""

    def process_unit(
        self, unit_id: str, action: ProcessingAction, *, actor: str, at: datetime
    ) -> ComponentUnit:
        with self._write(actor, at) as who:
            processed = apply_processing(self._fetch(unit_id), action, at)
            self._store.execute(
                f"UPDATE component_units SET {_STAMP_COLUMNS[action]} = ?,"
                " expires_at = ? WHERE unit_id = ?",
                (format_datetime(at), format_datetime(processed.expires_at), unit_id),
            )
            detail = f"expires {format_datetime(processed.expires_at)}"
            self._audit_unit(who, f"component.{action.value}", unit_id, detail)
            return processed

    def discard_unit(
        self, unit_id: str, reason: DiscardReason, *, actor: str, notes: str = ""
    ) -> ComponentUnit:
        cleaned = validate_discard(reason, notes)
        with self._write(actor) as who:
            unit = self._fetch(unit_id)
            moved = unit.transition_to(ComponentStatus.DISCARDED, discard_reason=reason)
            final_notes = cleaned or unit.notes
            self._store.execute(
                "UPDATE component_units SET status = 'discarded', discard_reason = ?,"
                " notes = ? WHERE unit_id = ?",
                (reason.value, final_notes, unit_id),
            )
            self._audit_unit(
                who,
                "component.discard",
                unit_id,
                reason.value + (f": {cleaned}" if cleaned else ""),
            )
            return replace(moved, notes=final_notes)

    def expire_unit(self, unit_id: str, *, actor: str, at: datetime) -> ComponentUnit:
        with self._write(actor, at) as who:
            unit = self._fetch(unit_id)
            if at < unit.expires_at:
                block(f"{unit_id} expires {unit.expires_at.isoformat()}", "unit_not_expired_yet")
            moved = self._move(unit, ComponentStatus.EXPIRED)
            self._audit_unit(who, "component.expire", unit_id, format_datetime(unit.expires_at))
            return moved

    def release_unit(
        self, unit_id: str, *, actor: str, at: datetime | None = None
    ) -> ComponentUnit:
        with self._write(actor, at) as who:
            unit = self._fetch(unit_id)
            if unit.status is not ComponentStatus.QUARANTINED:
                # Reuse the state machine so the code stays stable.
                unit.transition_to(ComponentStatus.AVAILABLE)
            if at is not None:
                unit.ensure_ready_at(at)
            self._ensure_donations_released(unit)
            moved = self._move(unit, ComponentStatus.AVAILABLE)
            self._audit_unit(who, "component.release", unit_id, unit.blood_group.value)
            return moved

    def _ensure_donations_released(self, unit: ComponentUnit) -> None:
        rows = self._store.query(
            f"{ANCESTOR_CTE} SELECT DISTINCT d.donation_id, d.status FROM lineage"
            " JOIN component_units u ON u.unit_id = lineage.unit_id"
            " JOIN donations d ON d.donation_id = u.donation_id",
            (unit.unit_id,),
        )
        if not rows:
            block(f"{unit.unit_id} has no source donation", "no_source_donation")
        unreleased = [
            f"{row['donation_id']} ({row['status']})"
            for row in rows
            if str(row["status"]) != DonationStatus.RELEASED.value
        ]
        if unreleased:
            block("unreleased source: " + ", ".join(sorted(unreleased)), "donation_not_released")
