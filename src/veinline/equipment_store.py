"""Persistence for the equipment register and its check history.

Recording a check and moving the asset are one transaction: a fail
quarantines the equipment into ``maintenance`` in the same write
that ledgers the visit, so there is no window where a failed
analyser still reads as in service. The audit row rides along.
"""

from __future__ import annotations

from datetime import date, datetime

from veinline import equipment as eq
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import format_datetime


class EquipmentStore(Repository):
    """Equipment assets and calibration/maintenance checks."""

    def add_equipment(self, equipment: eq.Equipment, *, actor: str) -> eq.Equipment:
        """Register an asset; serial numbers are unique across kinds."""
        checked = eq.validate_equipment(equipment)
        if checked.status is eq.EquipmentStatus.RETIRED:
            block("new equipment starts in service or maintenance",
                  "equipment_must_start_active")
        with self._write(actor) as registrar:
            self._require_new("equipment", checked.equipment_id, "duplicate_equipment")
            if self._exists("SELECT 1 FROM equipment WHERE serial_number = ?",
                            (checked.serial_number,)):
                block(f"serial number {checked.serial_number} is already registered",
                      "duplicate_serial_number")
            self._insert("equipment", checked)
            detail = f"{checked.kind.value} {checked.serial_number} at {checked.location}"
            self._audit_event(registrar, "equipment.add", checked.equipment_id, detail)
        return self.get_equipment(checked.equipment_id)

    def get_equipment(self, equipment_id: str) -> eq.Equipment:
        return self._get("equipment", equipment_id, "equipment_not_found", eq.Equipment)

    def list_equipment(
        self, *, kind: eq.EquipmentKind | None = None, status: eq.EquipmentStatus | None = None,
        limit: int = 100, offset: int = 0,
    ) -> tuple[eq.Equipment, ...]:
        """Assets by next maintenance due date, soonest first."""
        filters: dict[str, object] = {"kind": kind, "status": status}
        return self._page("equipment", filters, "maintenance_due, equipment_id", eq.Equipment,
                          limit=limit, offset=offset)

    def record_check(
        self, equipment_id: str, kind: eq.CheckKind, outcome: eq.CheckOutcome, next_due: date, *,
        actor: str, at: datetime, notes: str = "",
    ) -> eq.EquipmentCheck:
        """Ledger a calibration/maintenance visit and move the asset.

        A pass advances that kind's due date and returns quarantined
        equipment to service; a fail quarantines it and leaves the
        due dates standing, so the overdue report keeps chasing it.
        """
        with self._write(actor, at) as performer:
            current = self.get_equipment(equipment_id)
            check = eq.validate_check(eq.EquipmentCheck(
                check_id=f"CHK-{self._count('SELECT COUNT(*) FROM equipment_checks') + 1}",
                equipment_id=current.equipment_id, kind=kind, performed_at=at,
                outcome=outcome, next_due=next_due, performed_by=performer, notes=notes))
            moved = eq.apply_check(current, check)
            self._insert("equipment_checks", check)
            self._update("equipment", current.equipment_id, {
                "status": moved.status.value,
                "calibration_due": (moved.calibration_due.isoformat()
                                    if moved.calibration_due else None),
                "maintenance_due": moved.maintenance_due.isoformat()})
            detail = (f"{kind.value} {outcome.value} at {format_datetime(at)};"
                      f" next due {next_due.isoformat()}; status {moved.status.value}")
            if check.notes:
                detail += f": {check.notes}"
            self._audit_event(performer, f"equipment.{kind.value}", current.equipment_id, detail)
        return check

    def checks_for(self, equipment_id: str) -> tuple[eq.EquipmentCheck, ...]:
        self.get_equipment(equipment_id)
        return self._page("equipment_checks", {"equipment_id": equipment_id},
                          "performed_at, check_id", eq.EquipmentCheck, limit=1000)

    def overdue(self, on: date) -> tuple[eq.OverdueEquipment, ...]:
        """Assets past a due date on ``on``, worst first."""
        return eq.overdue_report(self.list_equipment(limit=1000), on)
