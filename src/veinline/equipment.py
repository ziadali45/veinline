"""Equipment register: calibration, maintenance, overdue chasing.

Centrifuges, fridges, freezers, and analysers each carry a
calibration due date (where the kind needs one) and a maintenance
due date. A calibration or maintenance visit is recorded with its
outcome: a pass moves the due date on and returns the equipment to
service, a fail quarantines it in ``maintenance`` status until a
later pass releases it, because running donor samples on equipment
that just failed its checks is how bad results get released.
Retired equipment is history: it is never chased and never checked.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from veinline.failures import block, reject
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, parse_enum, require_identifier, require_text


class EquipmentKind(ParseableEnum):
    CENTRIFUGE = "centrifuge"
    FRIDGE = "fridge"
    FREEZER = "freezer"
    ANALYSER = "analyser"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> EquipmentKind:
        return parse_enum(cls, text, field="equipment_kind")

    @property
    def needs_calibration(self) -> bool:
        """Kinds whose readings are trusted only while calibrated.

        A fridge or freezer is temperature-mapped under maintenance;
        a centrifuge's speed and an analyser's measurements are
        calibration claims, so those two must carry a due date.
        """
        return self in (EquipmentKind.CENTRIFUGE, EquipmentKind.ANALYSER)


class EquipmentStatus(ParseableEnum):
    IN_SERVICE = "in_service"
    MAINTENANCE = "maintenance"
    RETIRED = "retired"

    @classmethod
    def parse(cls, text: str) -> EquipmentStatus:
        return parse_enum(cls, text, field="equipment_status")


class CheckKind(ParseableEnum):
    CALIBRATION = "calibration"
    MAINTENANCE = "maintenance"

    @classmethod
    def parse(cls, text: str) -> CheckKind:
        return parse_enum(cls, text, field="check_kind")


class CheckOutcome(ParseableEnum):
    PASS = "pass"
    FAIL = "fail"

    @classmethod
    def parse(cls, text: str) -> CheckOutcome:
        return parse_enum(cls, text, field="check_outcome")


@dataclass(frozen=True)
class Equipment:
    """One registered asset and when its next checks fall due."""

    equipment_id: str
    kind: EquipmentKind
    serial_number: str
    location: str
    calibration_due: date | None
    maintenance_due: date
    status: EquipmentStatus = EquipmentStatus.IN_SERVICE

    def due_date(self, kind: CheckKind) -> date | None:
        return self.calibration_due if kind is CheckKind.CALIBRATION else self.maintenance_due

    def overdue_kinds(self, on: date) -> tuple[CheckKind, ...]:
        """Check kinds past due on ``on``; retired kit is not chased.

        Due today is not overdue: the date is the last day the check
        may be done, matching how lot expiry dates are read.
        """
        if self.status is EquipmentStatus.RETIRED:
            return ()
        return tuple(kind for kind in CheckKind
                     if (due := self.due_date(kind)) is not None and due < on)

    def is_overdue(self, on: date) -> bool:
        return bool(self.overdue_kinds(on))

    def days_overdue(self, on: date) -> int:
        """Days past the earliest overdue due date, else zero."""
        overdue = [due for kind in self.overdue_kinds(on)
                   if (due := self.due_date(kind)) is not None]
        return max((on - due).days for due in overdue) if overdue else 0


def validate_equipment(equipment: Equipment) -> Equipment:
    """Return a normalised asset, refusing missing calibration policy."""
    if equipment.kind.needs_calibration and equipment.calibration_due is None:
        reject(f"a {equipment.kind.value} carries a calibration due date",
               "calibration_due_required")
    return replace(equipment,
        equipment_id=require_identifier(equipment.equipment_id, "equipment_id"),
        serial_number=require_text(equipment.serial_number, "serial_number"),
        location=require_text(equipment.location, "location"))


@dataclass(frozen=True)
class EquipmentCheck(Noted):
    """One calibration or maintenance visit and how it ended."""

    check_id: str
    equipment_id: str
    kind: CheckKind
    performed_at: datetime
    outcome: CheckOutcome
    next_due: date
    performed_by: str


def validate_check(check: EquipmentCheck) -> EquipmentCheck:
    """Return a normalised check; the next due date looks forward."""
    require_aware(check.performed_at, message="performed_at must carry a timezone")
    if check.next_due <= check.performed_at.date():
        reject("next_due must be after the day the check was performed",
               "next_due_not_after_check")
    return replace(check,
        check_id=require_identifier(check.check_id, "check_id"),
        equipment_id=require_identifier(check.equipment_id, "equipment_id"),
        performed_by=require_text(check.performed_by, "performed_by"),
        notes=check.notes.strip())


def apply_check(equipment: Equipment, check: EquipmentCheck) -> Equipment:
    """Equipment state after a check: pass releases, fail quarantines.

    A fail leaves both due dates untouched, so the overdue report
    keeps chasing the asset until a pass moves the date on. A pass
    on either kind returns quarantined equipment to service: the
    visit that fixed it is the release, whichever kind it was.
    """
    if equipment.status is EquipmentStatus.RETIRED:
        block(f"equipment {equipment.equipment_id} is retired", "equipment_retired")
    if check.equipment_id != equipment.equipment_id:
        reject("the check names different equipment", "check_equipment_mismatch")
    if check.outcome is CheckOutcome.FAIL:
        return replace(equipment, status=EquipmentStatus.MAINTENANCE)
    moved = (replace(equipment, calibration_due=check.next_due)
             if check.kind is CheckKind.CALIBRATION
             else replace(equipment, maintenance_due=check.next_due))
    return replace(moved, status=EquipmentStatus.IN_SERVICE)


@dataclass(frozen=True)
class OverdueEquipment:
    """One asset on the overdue report, with what is late and by how much."""

    equipment: Equipment
    overdue_kinds: tuple[CheckKind, ...]
    days_overdue: int


def overdue_report(equipment: tuple[Equipment, ...], on: date) -> tuple[OverdueEquipment, ...]:
    """Overdue assets worst-first: most days late, then equipment id."""
    late = [OverdueEquipment(item, item.overdue_kinds(on), item.days_overdue(on))
            for item in equipment if item.is_overdue(on)]
    return tuple(sorted(late, key=lambda entry: (-entry.days_overdue,
                                                 entry.equipment.equipment_id)))
