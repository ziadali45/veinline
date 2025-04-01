"""Persistence for the cord blood / stem cell registry.

Units are banked once and then move through reservation, release,
and discard; every move is one audited transaction on the shared
store, guarded by the unit's current status so two searches cannot
reserve the same unit. Search itself is a read: it grades and doses
every searchable unit in the domain layer and ranks the result, so
the stored facts stay the counts and typing, never a cached verdict
that a threshold change would silently stale.
"""

from __future__ import annotations

from dataclasses import dataclass

from veinline.blood import BloodGroup
from veinline.failures import block
from veinline.repository import Repository
from veinline.stemcell import (
    CordUnit,
    CordUnitStatus,
    ProcessingStatus,
    UnitMatch,
    validate_unit,
)

_TABLE = "cord_blood_units"


def _summary(unit: CordUnit) -> str:
    """Audit detail: typing, counts, group, and where the unit sits."""
    where = f"{unit.cryo_tank}/{unit.cryo_position}" if unit.cryo_tank else "not banked"
    return (f"{unit.hla.describe()}; {unit.blood_group.value}; {unit.volume_ml} ml; "
            f"TNC {unit.total_nucleated_cells}; CD34 {unit.cd34_cells}; "
            f"{unit.processing_status.value} at {where}")


@dataclass(frozen=True)
class SearchOutcome:
    """One recipient search: ranked candidates and how many were seen.

    ``matches`` holds every candidate at or above the match floor,
    adequate or not, best first, so a search with no adequate unit
    still shows the near misses and why each fell short.
    """

    matches: tuple[UnitMatch, ...]
    considered: int
    min_matched: int

    @property
    def adequate(self) -> tuple[UnitMatch, ...]:
        return tuple(match for match in self.matches if match.adequate)

    @property
    def has_adequate(self) -> bool:
        return any(match.adequate for match in self.matches)


class StemcellStore(Repository):
    """Cord blood units over a shared store; one transaction per move."""

    def add_unit(self, unit: CordUnit, *, actor: str) -> CordUnit:
        """Bank one collected unit; id and cryo position are unique.

        A unit enters available (or quarantined by processing status);
        entering already reserved or discarded would fabricate history
        the audit trail never saw, so those states are refused here
        even though the domain record can represent them.
        """
        checked = validate_unit(unit)
        if checked.status is not CordUnitStatus.AVAILABLE:
            block(f"a new unit enters available, not {checked.status.value}",
                  "unit_entry_status")
        with self._write(actor, at=checked.collected_at) as banker:
            self._require_new(_TABLE, checked.unit_id, "duplicate_cord_unit")
            if checked.cryo_tank is not None and self._exists(
                    f"SELECT 1 FROM {_TABLE} WHERE cryo_tank = ? AND cryo_position = ?",
                    (checked.cryo_tank, checked.cryo_position)):
                block(f"cryo position {checked.cryo_tank}/{checked.cryo_position} "
                      "is already occupied", "cryo_position_occupied")
            self._insert(_TABLE, checked)
            self._audit_event(banker, "stemcell.unit_added", checked.unit_id,
                              _summary(checked))
        return self.get_unit(checked.unit_id)

    def get_unit(self, unit_id: str) -> CordUnit:
        return self._get(_TABLE, unit_id.strip(), "cord_unit_not_found", CordUnit)

    def list_units(self, *, status: CordUnitStatus | None = None,
                   processing_status: ProcessingStatus | None = None,
                   blood_group: BloodGroup | None = None, cryo_tank: str | None = None,
                   limit: int = 100, offset: int = 0) -> tuple[CordUnit, ...]:
        """Registry listing in unit order, filtered as supplied."""
        return self._page(_TABLE, {"status": status, "processing_status": processing_status,
                                   "blood_group": blood_group, "cryo_tank": cryo_tank},
                          "unit_id", CordUnit, limit=limit, offset=offset)
