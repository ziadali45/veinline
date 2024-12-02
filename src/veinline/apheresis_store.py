"""Persistence for apheresis machines and appointments.

Every rule check for a booking runs inside the same write transaction
as the insert and its audit row, so a refused booking leaves no trace
and a landed one is always audited.
"""

from __future__ import annotations

from datetime import datetime

from veinline.apheresis import (
    ApheresisMachine,
    MachineStatus,
    Procedure,
    ensure_machine_transition,
    validate_machine,
)
from veinline.failures import block
from veinline.repository import Repository, chosen, page_records
from veinline.timeutil import format_datetime, utc_now


class ApheresisStore(Repository):
    """Apheresis scheduling over a shared store."""

    def get_machine(self, machine_id: str) -> ApheresisMachine:
        return self._get("apheresis_machines", machine_id, "machine_not_found", ApheresisMachine)

    def register_machine(self, machine: ApheresisMachine, *, actor: str) -> ApheresisMachine:
        with self._write(actor) as registrar:
            checked = validate_machine(machine)
            if checked.status is not MachineStatus.ACTIVE:
                block("a new machine starts active; move it explicitly",
                      "machine_must_start_active")
            self._require_new("apheresis_machines", checked.machine_id, "duplicate_machine")
            self._insert("apheresis_machines", checked)
            detail = f"{checked.site}: {', '.join(checked.procedures)}"
            self._audit_event(registrar, "apheresis_machine.register", checked.machine_id, detail)
        return checked

    def list_machines(self, *, site: str | None = None, status: MachineStatus | None = None,
                      procedure: Procedure | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[ApheresisMachine, ...]:
        capable = ("EXISTS (SELECT 1 FROM json_each(procedures) WHERE value = ?)",
                   procedure.value if procedure else None)
        candidates: list[tuple[str, object]] = [
            ("lower(site) = lower(?)", site), ("status = ?", status.value if status else None),
            capable,
        ]
        return page_records(self._store, "apheresis_machines", chosen(candidates),
                            "site, machine_id", (limit, offset), record_type=ApheresisMachine)

    def transition_machine(self, machine_id: str, target: MachineStatus, *, actor: str,
                           at: datetime | None = None) -> ApheresisMachine:
        """Move a machine's status; booked machines stay in service.

        Leaving active with future held appointments would strand
        donors, so those bookings must be cancelled or moved first.
        """
        moment = at or utc_now()
        with self._write(actor, moment) as changer:
            current = self.get_machine(machine_id)
            ensure_machine_transition(current.status, target)
            if target is not MachineStatus.ACTIVE:
                held = self._count(
                    "SELECT COUNT(*) FROM apheresis_appointments WHERE machine_id = ?"
                    " AND status IN ('booked', 'checked_in') AND starts_at >= ?",
                    (machine_id, format_datetime(moment)))
                if held:
                    block(f"machine {machine_id} holds {held} upcoming appointments",
                          "machine_has_bookings")
            self._update("apheresis_machines", machine_id, {"status": target.value})
            self._audit_event(changer, f"apheresis_machine.{target.value}", machine_id,
                              f"{current.status.value}->{target.value}")
        return self.get_machine(machine_id)
