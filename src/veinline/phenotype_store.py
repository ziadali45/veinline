"""Persistence for donor phenotyping and the rare-donor registry.

Recording replaces the donor's typing snapshot whole. Extending the
panel with newly typed antigens is ordinary recording; flipping or
dropping an established result, or toggling the Bombay marker, is a
correction and needs a stated reason, which is written to the audit
trail in the same transaction as the change it explains.
"""

from __future__ import annotations

from veinline.failures import block, missing
from veinline.phenotypes import (
    ANTIGEN_ORDER,
    DonorPhenotype,
    PhenotypeMethod,
    validate_phenotype,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime, stored_datetime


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
                self._execute(
                    "INSERT INTO donor_phenotype_results (donor_id, antigen, negative)"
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
        header = self._query_one(
            "SELECT tested_at, method, bombay, notes FROM donor_phenotypes WHERE donor_id = ?",
            (donor_id,))
        if header is None:
            return None
        rows = self._query(
            "SELECT antigen, negative FROM donor_phenotype_results WHERE donor_id = ?",
            (donor_id,))
        verdicts = {str(row["antigen"]): bool(row["negative"]) for row in rows}
        ordered = [name for name in ANTIGEN_ORDER if name in verdicts]
        return DonorPhenotype(
            donor_id=donor_id,
            negative_antigens=tuple(name for name in ordered if verdicts[name]),
            positive_antigens=tuple(name for name in ordered if not verdicts[name]),
            tested_at=stored_datetime(str(header["tested_at"])),
            method=PhenotypeMethod.parse(str(header["method"])),
            bombay=bool(header["bombay"]), notes=str(header["notes"]))
