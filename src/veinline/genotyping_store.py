"""Persistence for molecular genotyping panels and their reports.

Recording replaces the donor's panel whole, mirroring phenotyping:
adding a newly tested gene is ordinary recording, while changing or
dropping an established allele call is a correction and needs a
stated reason, audited in the same transaction. Predictions and
discrepancies are always derived from the stored calls at read time,
never stored, so a derivation-table fix re-reads history correctly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.errors import NotFoundError
from veinline.failures import block, missing, reject
from veinline.genotyping import (
    AlleleCall,
    Discrepancy,
    Gene,
    GenotypePanel,
    PredictedPhenotype,
    discrepancies_for,
    parse_variant_flag,
    predict_phenotype,
    validate_panel,
)
from veinline.orders import normalise_antigens
from veinline.phenotype_store import PhenotypeStore, is_recruitable
from veinline.phenotypes import DonorPhenotype
from veinline.repository import Repository
from veinline.timeutil import format_datetime, stored_datetime
from veinline.validation import validate_page


@dataclass(frozen=True)
class GenotypedDonor:
    """A donor with their panel and its prediction, as lists show them."""

    donor_id: str
    blood_group: BloodGroup
    active: bool
    panel: GenotypePanel
    predicted: PredictedPhenotype


@dataclass(frozen=True)
class DonorDiscrepancyReport:
    """One donor's serology-vs-genotype disagreements, if any."""

    donor_id: str
    blood_group: BloodGroup
    has_recorded_phenotype: bool
    discrepancies: tuple[Discrepancy, ...]

    @property
    def unexplained(self) -> int:
        return sum(1 for item in self.discrepancies if not item.explained)


def _summary(panel: GenotypePanel) -> str:
    calls = "; ".join(f"{call.gene.value} {'/'.join(call.alleles)}" for call in panel.calls)
    flags = ",".join(flag.code for flag in predict_phenotype(panel).variant_flags)
    return f"{calls}; assay {panel.assay}" + (f"; variants {flags}" if flags else "")


def _corrections(old: GenotypePanel, new: GenotypePanel) -> list[str]:
    """Established calls the new panel contradicts or drops."""
    changes = []
    for call in old.calls:
        replacement = new.call_for(call.gene)
        if replacement is None:
            changes.append(f"{call.gene.value} {'/'.join(call.alleles)} dropped")
        elif replacement.alleles != call.alleles:
            changes.append(f"{call.gene.value} {'/'.join(call.alleles)}"
                           f"->{'/'.join(replacement.alleles)}")
    return changes


class GenotypingStore(Repository):
    """Genotype panels over a shared store."""

    def record_panel(self, panel: GenotypePanel, *, actor: str,
                     correction_reason: str = "") -> GenotypePanel:
        checked = validate_panel(panel)
        with self._write(actor, at=checked.tested_at) as recorder:
            self._store.get_donor(checked.donor_id)
            existing = self._load(checked.donor_id)
            changes = _corrections(existing, checked) if existing is not None else []
            reason = correction_reason.strip()
            if changes and not reason:
                block(f"correcting {checked.donor_id} genotype ({'; '.join(changes)})"
                      " requires a correction reason", "correction_reason_required")
            self._execute(
                "INSERT INTO donor_genotypes (donor_id, tested_at, assay, notes)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (donor_id) DO UPDATE SET"
                " tested_at = excluded.tested_at, assay = excluded.assay,"
                " notes = excluded.notes",
                (checked.donor_id, format_datetime(checked.tested_at), checked.assay,
                 checked.notes))
            self._execute("DELETE FROM donor_genotype_calls WHERE donor_id = ?",
                          (checked.donor_id,))
            for call in checked.calls:
                self._execute("INSERT INTO donor_genotype_calls"
                              " (donor_id, gene, allele_one, allele_two) VALUES (?, ?, ?, ?)",
                              (checked.donor_id, call.gene.value, *call.alleles))
            detail = _summary(checked)
            if changes:
                detail += f"; corrected {'; '.join(changes)}; reason: {reason}"
            action = "genotype.corrected" if changes else "genotype.recorded"
            self._audit_event(recorder, action, checked.donor_id, detail)
        return checked

    def get_panel(self, donor_id: str) -> GenotypePanel:
        self._store.get_donor(donor_id)
        panel = self._load(donor_id)
        if panel is None:
            missing(f"donor {donor_id} has no recorded genotype panel", "genotype_not_found")
        return panel

    def predicted_phenotype(self, donor_id: str) -> PredictedPhenotype:
        """The phenotype this donor's stored panel predicts."""
        return predict_phenotype(self.get_panel(donor_id))

    def _load(self, donor_id: str) -> GenotypePanel | None:
        header = self._query_one("SELECT tested_at, assay, notes FROM donor_genotypes"
                                 " WHERE donor_id = ?", (donor_id,))
        if header is None:
            return None
        rows = self._query("SELECT gene, allele_one, allele_two FROM donor_genotype_calls"
                           " WHERE donor_id = ?", (donor_id,))
        calls = tuple(AlleleCall(Gene.parse(str(row["gene"])), str(row["allele_one"]),
                                 str(row["allele_two"])) for row in rows)
        return validate_panel(GenotypePanel(
            donor_id=donor_id, calls=calls,
            tested_at=stored_datetime(str(header["tested_at"])),
            assay=str(header["assay"]), notes=str(header["notes"])))

    def _entries(self, on: date) -> tuple[GenotypedDonor, ...]:
        """Every genotyped donor with group, activity, and prediction."""
        rows = self._query(
            "SELECT donors.donor_id, donors.blood_group, donors.permanently_deferred,"
            " donors.deferred_until FROM donors"
            " JOIN donor_genotypes ON donor_genotypes.donor_id = donors.donor_id"
            " ORDER BY donors.donor_id")
        entries = []
        for row in rows:
            panel = self._load(str(row["donor_id"]))
            if panel is None:  # joined above, so this is defensive
                missing(f"donor {row['donor_id']} has no genotype panel", "genotype_not_found")
            entries.append(GenotypedDonor(
                donor_id=panel.donor_id, panel=panel, predicted=predict_phenotype(panel),
                blood_group=BloodGroup.parse(str(row["blood_group"])),
                active=is_recruitable(row, on)))
        return tuple(entries)

    def _recorded_phenotype(self, donor_id: str) -> DonorPhenotype | None:
        try:
            return PhenotypeStore(self._store).get_phenotype(donor_id)
        except NotFoundError as exc:
            if exc.code != "phenotype_not_found":
                raise
            return None

    def discrepancy_report(self, donor_id: str | None = None, *, limit: int = 100,
                           offset: int = 0) -> tuple[DonorDiscrepancyReport, ...]:
        """Serology-vs-genotype disagreements, one report per donor.

        With ``donor_id`` that donor's report is returned even when
        concordant (an empty discrepancy tuple is the answer); without
        it, only genotyped donors who actually disagree are listed.
        """
        validate_page(limit, offset)
        entries = self._entries(date.today())
        if donor_id is not None:
            self.get_panel(donor_id)  # distinguishes unknown donor from no panel
            entries = tuple(entry for entry in entries if entry.donor_id == donor_id)
        reports = []
        for entry in entries:
            recorded = self._recorded_phenotype(entry.donor_id)
            found = discrepancies_for(entry.panel, recorded, entry.blood_group)
            if found or donor_id is not None:
                reports.append(DonorDiscrepancyReport(
                    donor_id=entry.donor_id, blood_group=entry.blood_group,
                    has_recorded_phenotype=recorded is not None, discrepancies=found))
        return tuple(reports[offset:offset + limit])

    def donors_by_variant(self, flag: str, *, required_antigens: tuple[str, ...] = (),
                          active_only: bool = False, on: date | None = None,
                          limit: int = 100, offset: int = 0) -> tuple[GenotypedDonor, ...]:
        """Donors whose panel carries one variant flag.

        ``required_antigens`` additionally keeps only donors predicted
        negative for every antigen named, so a variant list can double
        as a recruitment shortlist.
        """
        validate_page(limit, offset)
        code = parse_variant_flag(flag)
        required = set(normalise_antigens(required_antigens))
        entries = [entry for entry in self._entries(on or date.today())
                   if entry.predicted.has_flag(code)
                   and required <= entry.predicted.antigen_negative_set
                   and (entry.active or not active_only)]
        return tuple(entries[offset:offset + limit])

    def predicted_match(self, required_antigens: tuple[str, ...], *,
                        blood_group: BloodGroup | None = None, on: date | None = None,
                        limit: int = 100, offset: int = 0) -> tuple[GenotypedDonor, ...]:
        """Active donors predicted antigen-negative for a patient's need.

        This is the genotype feeding rare-donor matching: a predicted
        negative counts exactly where a tested serology negative does
        in ``PhenotypeStore.match_donors``, and an untested gene never
        matches. With ``blood_group`` (the patient's group) only
        red-cell-compatible donors qualify, exact group first.
        """
        validate_page(limit, offset)
        if not required_antigens:
            reject("matching needs at least one required antigen-negative",
                   "match_without_requirements")
        required = set(normalise_antigens(required_antigens))
        entries = [entry for entry in self._entries(on or date.today())
                   if entry.active and required <= entry.predicted.antigen_negative_set
                   and (blood_group is None or compatible(
                       entry.blood_group, blood_group, ComponentType.RED_CELLS))]
        entries.sort(key=lambda entry: (entry.blood_group is not blood_group, entry.donor_id))
        return tuple(entries[offset:offset + limit])
