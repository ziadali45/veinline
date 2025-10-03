"""Persistence for the rare blood programme.

Every mutation runs its rule checks inside the same transaction as
the insert/update and its audit row, under a non-blank actor.
Search derives activity from the donor record on read (deferral
state changes without touching the registry), so a donor deferred
today drops out of recall matches immediately instead of stranding
a stored ``active`` flag beside a current deferral.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from veinline import rare_blood as rb
from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.phenotype_store import is_recruitable
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now


@dataclass(frozen=True)
class RareDonorHit:
    """One registry donor beside the facts a search ranks by."""

    registration: rb.RareDonorRegistration
    blood_group: BloodGroup
    active: bool  # contactable and recruitable on the search date
    extra_negatives: int


@dataclass(frozen=True)
class RareSearchResult:
    """Donors and frozen units matching one antigen profile."""

    required_antigens: tuple[str, ...]
    donors: tuple[RareDonorHit, ...]
    frozen_units: tuple[rb.FrozenRareUnit, ...]

    @property
    def found(self) -> bool:
        return bool(self.donors or self.frozen_units)


class RareBloodStore(Repository):
    """Registry, frozen inventory, thaw checks, and requests."""

    def register_donor(self, entry: rb.RareDonorRegistration, *, actor: str,
                       today: date | None = None) -> rb.RareDonorRegistration:
        """Register one donor; the donor record must already exist."""
        with self._write(actor) as recorder:
            self._store.get_donor(entry.donor_id.strip())
            stored = rb.validate_registration(
                replace(entry, actor=recorder), today=today or utc_now().date())
            self._require_new("rare_donor_registrations", stored.donor_id,
                              "duplicate_rare_donor_registration")
            self._insert("rare_donor_registrations", stored)
            self._audit_event(
                recorder, "rare_donor.registered", stored.donor_id,
                f"{stored.definition.label} {stored.country_code} "
                f"negative {','.join(stored.negative_antigens)} "
                f"status {stored.status.value} "
                f"international={stored.consent_international}")
        return stored

    def get_registration(self, donor_id: str) -> rb.RareDonorRegistration:
        return self._get("rare_donor_registrations", donor_id.strip(),
                         "rare_donor_not_found", rb.RareDonorRegistration)

    def find_registration(self, donor_id: str) -> rb.RareDonorRegistration | None:
        row = self._query_one(
            "SELECT * FROM rare_donor_registrations WHERE donor_id = ?",
            (donor_id.strip(),))
        return None if row is None else from_row(rb.RareDonorRegistration, row)

    def list_registrations(self, *, phenotype_code: rb.RarePhenotypeCode | None = None,
                           status: rb.RegistryStatus | None = None, limit: int = 100,
                           offset: int = 0) -> tuple[rb.RareDonorRegistration, ...]:
        return self._page("rare_donor_registrations",
                          {"phenotype_code": phenotype_code, "status": status},
                          "phenotype_code, donor_id", rb.RareDonorRegistration,
                          limit=limit, offset=offset)

    def get_frozen_unit(self, frozen_unit_id: str) -> rb.FrozenRareUnit:
        return self._get("frozen_rare_units", frozen_unit_id.strip(),
                         "frozen_rare_unit_not_found", rb.FrozenRareUnit)

    def list_frozen_units(self, *, phenotype_code: rb.RarePhenotypeCode | None = None,
                          status: rb.FrozenUnitStatus | None = None, limit: int = 100,
                          offset: int = 0) -> tuple[rb.FrozenRareUnit, ...]:
        return self._page("frozen_rare_units",
                          {"phenotype_code": phenotype_code, "status": status},
                          "frozen_expires_on, frozen_unit_id", rb.FrozenRareUnit,
                          limit=limit, offset=offset)

    def search_profile(self, required_antigens: tuple[str, ...] = (), *,
                       phenotype_code: rb.RarePhenotypeCode | None = None,
                       patient_group: BloodGroup | None = None,
                       on: date | None = None, include_inactive: bool = False,
                       limit: int = 100, offset: int = 0) -> RareSearchResult:
        """Donors and frozen units matching an antigen profile.

        A required antigen matches only a tested negative; with a
        patient group, only red-cell-compatible donors/units list,
        exact group first. Donors rank by extra typed negatives
        (breadth for multiply-immunised patients), frozen units by
        earliest frozen expiry. Expired frozen units never list.
        """
        required = rb.normalise_rare_antigens(required_antigens)
        day = on or utc_now().date()
        donors = [hit for hit in self._donor_hits(required, day)
                  if (phenotype_code is None
                      or hit.registration.phenotype_code is phenotype_code)
                  and (include_inactive or hit.active)
                  and self._group_ok(hit.blood_group, patient_group)]
        units = [unit for unit in self._all_frozen_units()
                 if unit.status is rb.FrozenUnitStatus.FROZEN
                 and not unit.is_expired(day)
                 and (phenotype_code is None or unit.phenotype_code is phenotype_code)
                 and rb.matches_antigen_profile(unit.negative_antigens, required)
                 and self._group_ok(unit.blood_group, patient_group)]
        donors.sort(key=lambda hit: (hit.blood_group is not patient_group,
                                     -hit.extra_negatives,
                                     hit.registration.donor_id))
        units.sort(key=lambda unit: (unit.blood_group is not patient_group,
                                     unit.frozen_expires_on, unit.frozen_unit_id))
        return RareSearchResult(
            required_antigens=required,
            donors=self._page_of(donors, limit, offset),
            frozen_units=self._page_of(units, limit, offset))

    @staticmethod
    def _group_ok(group: BloodGroup, patient_group: BloodGroup | None) -> bool:
        return patient_group is None or compatible(
            group, patient_group, ComponentType.RED_CELLS)

    def _donor_hits(self, required: tuple[str, ...],
                    day: date) -> list[RareDonorHit]:
        rows = self._query(
            "SELECT donors.donor_id, donors.blood_group,"
            " donors.permanently_deferred, donors.deferred_until FROM donors"
            " JOIN rare_donor_registrations"
            " ON rare_donor_registrations.donor_id = donors.donor_id"
            " ORDER BY donors.donor_id")
        hits = []
        for row in rows:
            entry = self.get_registration(str(row["donor_id"]))
            if not rb.matches_antigen_profile(entry.negative_antigens, required):
                continue
            hits.append(RareDonorHit(
                registration=entry,
                blood_group=BloodGroup.parse(str(row["blood_group"])),
                active=entry.contactable and is_recruitable(row, day),
                extra_negatives=rb.extra_negative_count(
                    entry.negative_antigens, required)))
        return hits

    def _all_frozen_units(self) -> tuple[rb.FrozenRareUnit, ...]:
        return self._query_records(
            rb.FrozenRareUnit,
            "SELECT * FROM frozen_rare_units ORDER BY frozen_unit_id")
