"""Persistence for hospital customers.

Only an active hospital may place orders; suspension is the lever for
a hospital whose ordering is paused (contract dispute, failed audit)
without erasing its history. That check lives here so every intake
path shares it.
"""

from __future__ import annotations

from veinline.failures import block
from veinline.orders import (
    Hospital,
    HospitalStatus,
    hospital_transition_refusal,
    validate_hospital,
)
from veinline.repository import Repository


class HospitalStore(Repository):
    """Hospitals over a shared store; one transaction per mutation."""

    def create_hospital(self, hospital: Hospital, *, actor: str) -> Hospital:
        checked = validate_hospital(hospital)
        if checked.status is not HospitalStatus.ACTIVE:
            block("a new hospital starts active", "hospital_must_start_active")
        with self._write(actor) as creator:
            self._require_new("hospitals", checked.hospital_id, "duplicate_hospital")
            self._insert("hospitals", checked)
            self._audit(creator, "hospital.create", "hospital", checked.hospital_id, checked.name)
        return self.get_hospital(checked.hospital_id)

    def get_hospital(self, hospital_id: str) -> Hospital:
        return self._get("hospitals", hospital_id, "hospital_not_found", Hospital)

    def list_hospitals(
        self,
        *,
        status: HospitalStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Hospital, ...]:
        return self._page(
            "hospitals", {"status": status}, "hospital_id", Hospital, limit=limit, offset=offset
        )

    def transition_hospital(
        self, hospital_id: str, target: HospitalStatus, *, actor: str
    ) -> Hospital:
        with self._write(actor) as changer:
            current = self.get_hospital(hospital_id)
            refusal = hospital_transition_refusal(current.status, target)
            if refusal is not None:
                block(f"{hospital_id}: {current.status.value} -> {target.value}", refusal)
            self._update("hospitals", hospital_id, {"status": target.value})
            detail = f"{current.status.value}->{target.value}"
            self._audit(changer, f"hospital.{target.value}", "hospital", hospital_id, detail)
        return self.get_hospital(hospital_id)

    def require_ordering_hospital(self, hospital_id: str) -> Hospital:
        """The hospital, if it may place orders right now."""
        hospital = self.get_hospital(hospital_id)
        if hospital.status is HospitalStatus.SUSPENDED:
            block(f"hospital {hospital_id} is suspended and cannot order", "hospital_suspended")
        if hospital.status is HospitalStatus.CLOSED:
            block(f"hospital {hospital_id} is closed and cannot order", "hospital_closed")
        return hospital
