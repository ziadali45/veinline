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

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import BloodGroup
from veinline.failures import block, reject
from veinline.records import from_row
from veinline.repository import Repository
from veinline.stemcell import (
    MIN_MATCHED_ALLELES,
    CordUnit,
    CordUnitStatus,
    DiscardReason,
    HlaTyping,
    ProcessingStatus,
    UnitMatch,
    assess_unit,
    rank_matches,
    require_min_matched,
    require_recipient_weight,
    validate_hla,
    validate_unit,
)
from veinline.timeutil import format_datetime
from veinline.validation import require_text, validate_page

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
    adequate_count: int = 0

    @property
    def adequate(self) -> tuple[UnitMatch, ...]:
        return tuple(match for match in self.matches if match.adequate)

    @property
    def has_adequate(self) -> bool:
        # Counted before paging, so a later page cannot hide the
        # adequate unit that makes the search answer positive.
        return self.adequate_count > 0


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

    def search(self, recipient_hla: HlaTyping, recipient_weight_kg: float, *,
               min_matched: int = MIN_MATCHED_ALLELES,
               blood_group: BloodGroup | None = None, limit: int = 100,
               offset: int = 0) -> SearchOutcome:
        """Ranked candidates at or above the match floor for a recipient.

        Only searchable units (available and cryopreserved) are
        considered; ``blood_group`` narrows that pool to an exact
        group when a centre's policy asks for it. Candidates below
        the dose floors stay in the result flagged inadequate, so a
        negative answer explains itself.
        """
        typing = validate_hla(recipient_hla)
        weight = require_recipient_weight(recipient_weight_kg)
        floor = require_min_matched(min_matched)
        validate_page(limit, offset)
        rows = self._query(
            f"SELECT * FROM {_TABLE} WHERE status = ? AND processing_status = ?"
            " ORDER BY unit_id",
            (CordUnitStatus.AVAILABLE.value, ProcessingStatus.CRYOPRESERVED.value))
        pool = [from_row(CordUnit, row) for row in rows]
        if blood_group is not None:
            pool = [unit for unit in pool if unit.blood_group is blood_group]
        assessed = [assess_unit(unit, typing, weight, min_matched=floor) for unit in pool]
        candidates = [match for match in assessed if match.grade.matched >= floor]
        ranked = rank_matches(candidates)
        return SearchOutcome(matches=ranked[offset:offset + limit], considered=len(pool),
                             min_matched=floor,
                             adequate_count=sum(1 for match in ranked if match.adequate))

    def reserve(self, unit_id: str, recipient_ref: str, recipient_hla: HlaTyping,
                recipient_weight_kg: float, *, actor: str, at: datetime,
                min_matched: int = MIN_MATCHED_ALLELES) -> UnitMatch:
        """Hold an adequate unit for one recipient, or refuse the hold.

        Reservation re-checks grade and dose at hold time rather than
        trusting an earlier search: the recipient, weight, or floor
        may have changed since, and an inadequate hold would take a
        unit out of circulation for a graft it cannot support.
        """
        recipient = require_text(recipient_ref, "recipient_ref",
                                 message="recipient reference must not be blank")
        with self._move(unit_id, actor, at) as (unit, holder):
            self._require_searchable(unit)
            match = assess_unit(unit, recipient_hla, recipient_weight_kg,
                                min_matched=min_matched)
            if not match.adequate:
                block(f"unit {unit.unit_id} is not adequate for {recipient}: "
                      f"{', '.join(match.refusal_codes)} (grade {match.grade.label})",
                      "unit_not_adequate")
            moved = self._update_guarded(
                _TABLE, unit.unit_id,
                {"status": CordUnitStatus.RESERVED.value, "reserved_for": recipient,
                 "reserved_at": format_datetime(at)},
                ("status", CordUnitStatus.AVAILABLE.value))
            if not moved:
                block(f"unit {unit.unit_id} was just reserved by another search",
                      "cord_unit_reserved")
            self._audit_event(holder, "stemcell.unit_reserved", unit.unit_id,
                              f"for {recipient}; grade {match.grade.label}; "
                              f"TNC/kg {match.dose.tnc_per_kg}; "
                              f"CD34/kg {match.dose.cd34_per_kg}")
        held = replace(unit, status=CordUnitStatus.RESERVED, reserved_for=recipient,
                       reserved_at=at)
        return replace(match, unit=held)

    def release(self, unit_id: str, *, actor: str, at: datetime,
                reason: str = "") -> CordUnit:
        """Return a reserved unit to the searchable pool."""
        with self._move(unit_id, actor, at) as (unit, releaser):
            if unit.status is not CordUnitStatus.RESERVED:
                block(f"unit {unit.unit_id} is {unit.status.value}, not reserved",
                      "cord_unit_not_reserved")
            self._update(_TABLE, unit.unit_id,
                         {"status": CordUnitStatus.AVAILABLE.value, "reserved_for": None,
                          "reserved_at": None})
            detail = f"released from {unit.reserved_for}"
            self._audit_event(releaser, "stemcell.unit_released", unit.unit_id,
                              detail + (f"; reason: {reason.strip()}" if reason.strip() else ""))
        return self.get_unit(unit.unit_id)

    def discard(self, unit_id: str, reason: DiscardReason, *, actor: str, at: datetime,
                notes: str = "") -> CordUnit:
        """Discard a unit for a closed reason; reserved units release first."""
        detail = notes.strip()
        if reason is DiscardReason.OTHER and not detail:
            reject("discard reason 'other' needs the detail in notes",
                   "discard_detail_required")
        with self._move(unit_id, actor, at) as (unit, discarder):
            if unit.status is CordUnitStatus.DISCARDED:
                block(f"unit {unit.unit_id} is already discarded", "cord_unit_discarded")
            if unit.status is CordUnitStatus.RESERVED:
                block(f"unit {unit.unit_id} is reserved for {unit.reserved_for}; "
                      "release it before discarding", "cord_unit_reserved")
            combined = "; ".join(part for part in (unit.notes, detail) if part)
            self._update(_TABLE, unit.unit_id,
                         {"status": CordUnitStatus.DISCARDED.value,
                          "discard_reason": reason.value, "notes": combined})
            self._audit_event(discarder, "stemcell.unit_discarded", unit.unit_id,
                              f"{reason.value}" + (f"; {detail}" if detail else ""))
        return self.get_unit(unit.unit_id)

    @contextmanager
    def _move(self, unit_id: str, actor: str, at: datetime) -> Iterator[tuple[CordUnit, str]]:
        """One audited move: write transaction with the unit loaded inside it."""
        with self._write(actor, at=at) as mover:
            yield self.get_unit(unit_id), mover

    @staticmethod
    def _require_searchable(unit: CordUnit) -> None:
        if unit.status is CordUnitStatus.DISCARDED:
            block(f"unit {unit.unit_id} is discarded", "cord_unit_discarded")
        if unit.status is CordUnitStatus.RESERVED:
            block(f"unit {unit.unit_id} is reserved for {unit.reserved_for}",
                  "cord_unit_reserved")
        if unit.processing_status is not ProcessingStatus.CRYOPRESERVED:
            block(f"unit {unit.unit_id} is {unit.processing_status.value}, "
                  "not cryopreserved", "cord_unit_not_cryopreserved")
