"""Persistence for donor phenotyping and the rare-donor registry.

Recording replaces the donor's typing snapshot whole. Extending the
panel with newly typed antigens is ordinary recording; flipping or
dropping an established result, or toggling the Bombay marker, is a
correction and needs a stated reason, which is written to the audit
trail in the same transaction as the change it explains.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.failures import block, missing, reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import (
    ANTIGEN_ORDER,
    AntigenCoverage,
    DonorPhenotype,
    PhenotypeCoverage,
    PhenotypedDonor,
    PhenotypeMethod,
    classify_rare,
    matches_antigen_requirements,
    validate_phenotype,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime, stored_datetime
from veinline.validation import validate_page


def _summary(phenotype: DonorPhenotype) -> str:
    parts = [f"negative {','.join(phenotype.negative_antigens) or '-'}",
             f"positive {','.join(phenotype.positive_antigens) or '-'}",
             f"method {phenotype.method.value}"]
    if phenotype.bombay:
        parts.append("Bombay marker")
    return "; ".join(parts)


def _corrections(old: DonorPhenotype, new: DonorPhenotype) -> list[str]:
    """Established facts the new snapshot contradicts or drops."""
    changes = []
    for antigen in ANTIGEN_ORDER:
        was = antigen in old.negative_antigens, antigen in old.positive_antigens
        now = antigen in new.negative_antigens, antigen in new.positive_antigens
        if any(was) and was != now:
            before = "negative" if was[0] else "positive"
            after = "negative" if now[0] else "positive" if now[1] else "untyped"
            changes.append(f"{antigen} {before}->{after}")
    if old.bombay is not new.bombay:
        changes.append(f"Bombay marker {'set' if new.bombay else 'cleared'}")
    return changes


def is_recruitable(row: sqlite3.Row, on: date) -> bool:
    """Recruitable on ``on``: no permanent or current temporary deferral."""
    if row["permanently_deferred"]:
        return False
    deferred_until = row["deferred_until"]
    return deferred_until is None or date.fromisoformat(str(deferred_until)) <= on


class PhenotypeStore(Repository):
    """Donor phenotypes over a shared store."""

    def record_phenotype(self, phenotype: DonorPhenotype, *, actor: str,
                         correction_reason: str = "") -> DonorPhenotype:
        checked = validate_phenotype(phenotype)
        with self._write(actor, at=checked.tested_at) as recorder:
            self._store.get_donor(checked.donor_id)
            existing = self._load(checked.donor_id)
            changes = _corrections(existing, checked) if existing is not None else []
            reason = correction_reason.strip()
            if changes and not reason:
                block(f"correcting {checked.donor_id} phenotype ({'; '.join(changes)})"
                      " requires a correction reason", "correction_reason_required")
            self._execute(
                "INSERT INTO donor_phenotypes (donor_id, tested_at, method, bombay, notes)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (donor_id) DO UPDATE SET"
                " tested_at = excluded.tested_at, method = excluded.method,"
                " bombay = excluded.bombay, notes = excluded.notes",
                (checked.donor_id, format_datetime(checked.tested_at), checked.method.value,
                 int(checked.bombay), checked.notes))
            self._execute("DELETE FROM donor_phenotype_results WHERE donor_id = ?",
                          (checked.donor_id,))
            for antigen in checked.typed_antigens:
                self._execute("INSERT INTO donor_phenotype_results (donor_id, antigen, negative)"
                              " VALUES (?, ?, ?)",
                              (checked.donor_id, antigen, int(checked.is_negative(antigen))))
            detail = _summary(checked)
            if changes:
                detail += f"; corrected {'; '.join(changes)}; reason: {reason}"
            action = "phenotype.corrected" if changes else "phenotype.recorded"
            self._audit_event(recorder, action, checked.donor_id, detail)
        return checked

    def get_phenotype(self, donor_id: str) -> DonorPhenotype:
        self._store.get_donor(donor_id)
        phenotype = self._load(donor_id)
        if phenotype is None:
            missing(f"donor {donor_id} has no recorded phenotype", "phenotype_not_found")
        return phenotype

    def _load(self, donor_id: str) -> DonorPhenotype | None:
        header = self._query_one("SELECT tested_at, method, bombay, notes FROM donor_phenotypes"
                                 " WHERE donor_id = ?", (donor_id,))
        if header is None:
            return None
        rows = self._query("SELECT antigen, negative FROM donor_phenotype_results"
                           " WHERE donor_id = ?", (donor_id,))
        verdicts = {str(row["antigen"]): bool(row["negative"]) for row in rows}
        ordered = [name for name in ANTIGEN_ORDER if name in verdicts]
        return DonorPhenotype(
            donor_id=donor_id,
            negative_antigens=tuple(name for name in ordered if verdicts[name]),
            positive_antigens=tuple(name for name in ordered if not verdicts[name]),
            tested_at=stored_datetime(str(header["tested_at"])),
            method=PhenotypeMethod.parse(str(header["method"])),
            bombay=bool(header["bombay"]), notes=str(header["notes"]))

    def rare_donors(self, *, required_antigens: tuple[str, ...] = (),
                    blood_group: BloodGroup | None = None, active_only: bool = False,
                    on: date | None = None, limit: int = 100,
                    offset: int = 0) -> tuple[PhenotypedDonor, ...]:
        """The rare-donor registry, optionally narrowed for a request.

        ``required_antigens`` keeps only rare donors typed negative
        for every one of them; inactive donors stay listed unless
        ``active_only`` asks for recruitable donors only.
        """
        return self._select(on, required_antigens, limit, offset,
                            keep=lambda entry: entry.classification.is_rare
                            and (entry.active or not active_only)
                            and (blood_group is None or entry.blood_group is blood_group))

    def match_donors(self, required_antigens: tuple[str, ...], *,
                     blood_group: BloodGroup | None = None, on: date | None = None,
                     limit: int = 100, offset: int = 0) -> tuple[PhenotypedDonor, ...]:
        """Active donors to recruit for a patient's antigen-negative need.

        Unlike the registry this is not limited to rare donors: any
        active donor typed negative for every required antigen
        qualifies. With ``blood_group`` (the patient's group) only
        red-cell-compatible donors qualify, exact group first.
        """
        if not required_antigens:
            reject("matching needs at least one required antigen-negative",
                   "match_without_requirements")
        return self._select(on, required_antigens, limit, offset,
                            keep=lambda entry: entry.active and (blood_group is None or compatible(
                                entry.blood_group, blood_group, ComponentType.RED_CELLS)),
                            sort_key=lambda entry: (entry.blood_group is not blood_group,
                                                    entry.donor_id))

    def _select(self, on: date | None, required_antigens: tuple[str, ...], limit: int,
                offset: int, *, keep: Callable[[PhenotypedDonor], bool],
                sort_key: Callable[[PhenotypedDonor], tuple[bool, str]] | None = None,
                ) -> tuple[PhenotypedDonor, ...]:
        """One page of phenotyped donors meeting requirements and ``keep``."""
        validate_page(limit, offset)
        required = normalise_antigens(required_antigens)
        entries = [entry for entry in self._entries(on or date.today())
                   if matches_antigen_requirements(entry.phenotype, required) and keep(entry)]
        if sort_key is not None:
            entries.sort(key=sort_key)
        return tuple(entries[offset:offset + limit])

    def coverage(self, *, on: date | None = None) -> PhenotypeCoverage:
        """Typing coverage across the active donor base, per antigen."""
        day = on or date.today()
        deferral_rows = self._query("SELECT permanently_deferred, deferred_until FROM donors")
        active_donors = sum(1 for row in deferral_rows if is_recruitable(row, day))
        entries = [entry for entry in self._entries(day) if entry.active]
        by_antigen = tuple(AntigenCoverage(
            antigen=name, active_donors=active_donors,
            typed_donors=sum(name in entry.phenotype.typed_antigens for entry in entries),
            negative_donors=sum(entry.phenotype.is_negative(name) for entry in entries))
            for name in ANTIGEN_ORDER)
        return PhenotypeCoverage(active_donors=active_donors, typed_donors=len(entries),
                                 rare_donors=sum(e.classification.is_rare for e in entries),
                                 by_antigen=by_antigen)

    def _entries(self, on: date) -> tuple[PhenotypedDonor, ...]:
        """Every phenotyped donor with group, activity, classification."""
        donor_rows = self._query(
            "SELECT donors.donor_id, donors.blood_group, donors.permanently_deferred,"
            " donors.deferred_until FROM donors"
            " JOIN donor_phenotypes ON donor_phenotypes.donor_id = donors.donor_id"
            " ORDER BY donors.donor_id")
        # The join guarantees a phenotype row, so _load cannot miss.
        return tuple(self._entry(row, on) for row in donor_rows)

    def _entry(self, row: sqlite3.Row, on: date) -> PhenotypedDonor:
        phenotype = self._load(str(row["donor_id"]))
        if phenotype is None:  # joined in _entries, so this is defensive
            missing(f"donor {row['donor_id']} has no recorded phenotype", "phenotype_not_found")
        return PhenotypedDonor(donor_id=phenotype.donor_id, phenotype=phenotype,
                               blood_group=BloodGroup.parse(str(row["blood_group"])),
                               active=is_recruitable(row, on),
                               classification=classify_rare(phenotype))
