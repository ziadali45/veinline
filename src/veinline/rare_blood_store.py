"""Persistence for the rare blood programme.

Every mutation runs its rule checks inside the same transaction as
the insert/update and its audit row, under a non-blank actor.
Search derives activity from the donor record on read (deferral
state changes without touching the registry), so a donor deferred
today drops out of recall matches immediately instead of stranding
a stored ``active`` flag beside a current deferral.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction

from veinline import rare_blood as rb
from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.failures import block, reject
from veinline.phenotype_store import is_recruitable
from veinline.rare_request_store import RareRequestMixin
from veinline.records import RecordT, from_row
from veinline.repository import Repository
from veinline.timeutil import format_datetime, utc_now


@dataclass(frozen=True)
class RareDonorHit:
    """One registry donor beside the facts a search ranks by."""

    registration: rb.RareDonorRegistration
    blood_group: BloodGroup  # donor group
    active: bool  # contactable and recruitable on the search date
    extra_negatives: int


@dataclass(frozen=True)
class RareSearchResult:
    """Donors and frozen units matching one antigen profile."""

    required_antigens: tuple[str, ...]  # profile searched
    donors: tuple[RareDonorHit, ...]
    frozen_units: tuple[rb.FrozenRareUnit, ...]

    @property
    def found(self) -> bool:
        return bool(self.donors or self.frozen_units)


@dataclass(frozen=True)
class ThawResult:
    """A thawed unit with its quality check and wash event."""

    unit: rb.FrozenRareUnit
    check: rb.ThawWashCheck
    event: rb.RareUnitEvent


@dataclass(frozen=True)
class PhenotypeCount:
    code: rb.RarePhenotypeCode
    donors: int
    frozen_units: int


@dataclass(frozen=True)
class RegistrySummary:
    """Rare programme totals; thaw rates exact, None when unmeasured."""

    registered_donors: int
    active_donors: int  # contactable and recruitable
    international_consent_donors: int
    by_phenotype: tuple[PhenotypeCount, ...]
    frozen_units: int
    thawed_units: int
    shipped_units: int
    discarded_units: int
    expired_frozen_units: int
    open_requests: int
    overdue_open_requests: int
    fulfilled_requests: int
    thaw_checks: int
    thaw_pass_rate: Fraction | None
    mean_recovery_pct: Fraction | None

    @property
    def action_needed(self) -> bool:
        return bool(self.expired_frozen_units or self.overdue_open_requests)


class RareBloodStore(RareRequestMixin, Repository):
    """Registry, frozen inventory, thaw checks, and requests."""

    def _list_page(self, table: str, filters: dict[str, object], order: str,
                   record_type: type[RecordT], *, limit: int, offset: int) -> tuple[RecordT, ...]:
        """One paged listing; the paging spelling lives here once."""
        return self._page(table, filters, order, record_type,
                          limit=limit, offset=offset)

    def register_donor(self, entry: rb.RareDonorRegistration, *, actor: str,
                       today: date | None = None) -> rb.RareDonorRegistration:
        """Register one donor; the donor record must already exist."""
        with self._write(actor) as recorder:
            self._store.get_donor(entry.donor_id.strip())
            registered = rb.validate_registration(
                replace(entry, actor=recorder), today=today or utc_now().date())
            self._require_new("rare_donor_registrations", registered.donor_id,
                              "duplicate_rare_donor_registration")
            self._insert("rare_donor_registrations", registered)
            self._audit_event(recorder, "rare_donor.registered", registered.donor_id,
                f"{registered.definition.label} {registered.country_code} "
                f"negative {','.join(registered.negative_antigens)} "
                f"status {registered.status.value} "
                f"international={registered.consent_international}")
        return registered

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
        return self._list_page(
            "rare_donor_registrations",
            {"phenotype_code": phenotype_code, "status": status},
            "phenotype_code, donor_id", rb.RareDonorRegistration, limit=limit, offset=offset)

    def get_frozen_unit(self, frozen_unit_id: str) -> rb.FrozenRareUnit:
        return self._get("frozen_rare_units", frozen_unit_id.strip(),
                         "frozen_rare_unit_not_found", rb.FrozenRareUnit)

    def list_frozen_units(self, *, phenotype_code: rb.RarePhenotypeCode | None = None,
                          status: rb.FrozenUnitStatus | None = None, limit: int = 100,
                          offset: int = 0) -> tuple[rb.FrozenRareUnit, ...]:
        return self._list_page(
            "frozen_rare_units", {"phenotype_code": phenotype_code, "status": status},
            "frozen_expires_on, frozen_unit_id", rb.FrozenRareUnit, limit=limit, offset=offset)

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

    def freeze_unit(self, unit: rb.FrozenRareUnit, *, event_id: str,
                    pre_volume_ml: int, post_volume_ml: int,
                    actor: str) -> rb.FrozenRareUnit:
        """Glycerolise and freeze one registered donor's rare unit.

        The unit's phenotype, group, and antigen profile must agree
        with the donor and registry records: a frozen unit is the
        stock a future patient trusts, so its label is never
        allowed to claim more than the registry typing proved.
        """
        with self._write(actor, at=unit.glycerolised_at) as freezer:
            donor = self._store.get_donor(unit.donor_id.strip())
            entry = self.get_registration(unit.donor_id)
            frozen = rb.validate_frozen_unit(replace(unit, actor=freezer))
            if frozen.status is not rb.FrozenUnitStatus.FROZEN:
                block("only a frozen-status unit can enter frozen inventory",
                      "freeze_status_not_frozen")
            if frozen.phenotype_code is not entry.phenotype_code:
                block(f"unit phenotype {frozen.phenotype_code.value} does not "
                      f"match registration {entry.phenotype_code.value}",
                      "phenotype_mismatch")
            if frozen.blood_group is not donor.blood_group:
                block(f"unit group {frozen.blood_group.value} does not match "
                      f"donor group {donor.blood_group.value}",
                      "blood_group_mismatch")
            if not set(frozen.negative_antigens) <= set(entry.negative_antigens):
                block("unit profile claims negatives the registry never typed",
                      "unit_profile_exceeds_registration")
            self._require_new("frozen_rare_units", frozen.frozen_unit_id,
                              "duplicate_frozen_rare_unit")
            if self._exists("SELECT 1 FROM frozen_rare_units"
                            " WHERE source_unit_id = ?", (frozen.source_unit_id,)):
                block(f"source unit {frozen.source_unit_id} is already frozen",
                      "duplicate_source_unit")
            event = rb.validate_event(rb.RareUnitEvent(
                event_id, frozen.frozen_unit_id,
                rb.RareUnitEventKind.GLYCEROLISATION,
                frozen.glycerol_method.value, frozen.glycerolised_at,
                frozen.glycerol_pct, pre_volume_ml, post_volume_ml, freezer,
                notes=frozen.notes))
            self._require_new("rare_unit_events", event.event_id,
                              "duplicate_rare_unit_event")
            self._insert("frozen_rare_units", frozen)
            self._insert("rare_unit_events", event)
            self._audit_event(freezer, "frozen_rare_unit.frozen", frozen.frozen_unit_id,
                f"{frozen.definition.label} {frozen.blood_group.value} "
                f"{frozen.glycerol_method.value} {frozen.glycerol_pct}% "
                f"at {frozen.storage_location} expires "
                f"{frozen.frozen_expires_on.isoformat()}")
        return frozen

    def thaw_unit(self, frozen_unit_id: str, *, check_id: str, event_id: str,
                  wash_method: rb.WashMethod, thawed_at: datetime,
                  pre_freeze_rbc_ml: int, recovered_rbc_ml: int,
                  haematocrit_pct: Fraction, haemolysis_pct: Fraction,
                  residual_glycerol_pct: Fraction, pre_volume_ml: int,
                  post_volume_ml: int, actor: str,
                  notes: str = "") -> ThawResult:
        """Deglycerolise one frozen unit and judge its quality.

        A passed check releases the unit as thawed until its
        post-thaw expiry; a failed check discards it in the same
        transaction, because washed cells cannot be re-frozen and
        a failed unit must never drift back into available stock.
        """
        with self._write(actor, at=thawed_at) as washer:
            unit = self.get_frozen_unit(frozen_unit_id)
            if unit.status is not rb.FrozenUnitStatus.FROZEN:
                block(f"unit {unit.frozen_unit_id} is {unit.status.value}, "
                      "not frozen", "frozen_unit_not_frozen")
            if thawed_at <= unit.glycerolised_at:
                reject("thaw must be after glycerolisation",
                       "thaw_before_glycerolisation")
            if unit.is_expired(thawed_at.date()):
                block(f"unit {unit.frozen_unit_id} expired frozen on "
                      f"{unit.frozen_expires_on.isoformat()}",
                      "frozen_unit_expired")
            check = rb.build_thaw_check(
                check_id, unit.frozen_unit_id, wash_method=wash_method,
                thawed_at=thawed_at, pre_freeze_rbc_ml=pre_freeze_rbc_ml,
                recovered_rbc_ml=recovered_rbc_ml,
                haematocrit_pct=haematocrit_pct, haemolysis_pct=haemolysis_pct,
                residual_glycerol_pct=residual_glycerol_pct, actor=washer,
                notes=notes)
            event = rb.validate_event(rb.RareUnitEvent(
                event_id, unit.frozen_unit_id,
                rb.RareUnitEventKind.DEGLYCEROLISATION, wash_method.value,
                thawed_at, residual_glycerol_pct, pre_volume_ml, post_volume_ml,
                washer, notes=notes.strip()))
            self._require_new("thaw_wash_checks", check.check_id,
                              "duplicate_thaw_wash_check")
            self._require_new("rare_unit_events", event.event_id,
                              "duplicate_rare_unit_event")
            status = (rb.FrozenUnitStatus.THAWED if check.passed
                      else rb.FrozenUnitStatus.DISCARDED)
            self._insert("thaw_wash_checks", check)
            self._insert("rare_unit_events", event)
            self._update("frozen_rare_units", unit.frozen_unit_id, {
                "status": status.value, "thawed_at": format_datetime(thawed_at),
                "post_thaw_expires_at": format_datetime(check.expires_at)})
            action = "frozen_rare_unit.thawed" if check.passed else \
                "frozen_rare_unit.thaw_failed"
            self._audit_event(washer, action, unit.frozen_unit_id,
                f"{wash_method.value} recovery {check.recovery_pct}% "
                f"passed={check.passed} "
                f"reasons {','.join(check.reason_codes) or 'none'} "
                f"expires {check.expires_at.isoformat()}")
            updated = self.get_frozen_unit(unit.frozen_unit_id)
        return ThawResult(unit=updated, check=check, event=event)

    def list_events(self, frozen_unit_id: str, *, limit: int = 100,
                    offset: int = 0) -> tuple[rb.RareUnitEvent, ...]:
        self.get_frozen_unit(frozen_unit_id)
        return self._list_page(
            "rare_unit_events", {"frozen_unit_id": frozen_unit_id.strip()},
            "occurred_at, event_id", rb.RareUnitEvent, limit=limit, offset=offset)

    def list_checks(self, frozen_unit_id: str, *, limit: int = 100,
                    offset: int = 0) -> tuple[rb.ThawWashCheck, ...]:
        self.get_frozen_unit(frozen_unit_id)
        return self._list_page(
            "thaw_wash_checks", {"frozen_unit_id": frozen_unit_id.strip()},
            "checked_at, check_id", rb.ThawWashCheck, limit=limit, offset=offset)

    def registry_summary(self, *, on: date | None = None) -> RegistrySummary:
        """Programme totals with exact thaw quality rates."""
        day = on or utc_now().date()
        registrations = self._query_records(
            rb.RareDonorRegistration,
            "SELECT * FROM rare_donor_registrations ORDER BY donor_id")
        units = self._all_frozen_units()
        checks = self._query_records(
            rb.ThawWashCheck, "SELECT * FROM thaw_wash_checks ORDER BY check_id")
        requests = self._query_records(
            rb.InternationalRareRequest,
            "SELECT * FROM international_rare_requests ORDER BY request_id")
        donor_counts = Counter(entry.phenotype_code for entry in registrations)
        frozen_counts = Counter(unit.phenotype_code for unit in units
                                if unit.status is rb.FrozenUnitStatus.FROZEN)
        by_phenotype = tuple(
            PhenotypeCount(code=definition.code,
                           donors=donor_counts[definition.code],
                           frozen_units=frozen_counts[definition.code])
            for definition in rb.RARE_PHENOTYPES)
        status_counts = Counter(unit.status for unit in units)
        passed = sum(check.passed for check in checks)
        return RegistrySummary(
            registered_donors=len(registrations),
            active_donors=sum(hit.active for hit in self._donor_hits((), day)),
            international_consent_donors=sum(
                entry.consent_international for entry in registrations),
            by_phenotype=by_phenotype,
            frozen_units=status_counts[rb.FrozenUnitStatus.FROZEN],
            thawed_units=status_counts[rb.FrozenUnitStatus.THAWED],
            shipped_units=status_counts[rb.FrozenUnitStatus.SHIPPED],
            discarded_units=status_counts[rb.FrozenUnitStatus.DISCARDED],
            expired_frozen_units=sum(unit.is_expired(day) for unit in units),
            open_requests=sum(request.status.is_open for request in requests),
            overdue_open_requests=sum(
                request.status.is_open and request.needed_by.date() < day
                for request in requests),
            fulfilled_requests=sum(
                request.status is rb.RequestStatus.FULFILLED
                for request in requests),
            thaw_checks=len(checks),
            thaw_pass_rate=(Fraction(passed, len(checks)) if checks else None),
            mean_recovery_pct=(
                sum((check.recovery_pct for check in checks), Fraction(0))
                / len(checks) if checks else None))
