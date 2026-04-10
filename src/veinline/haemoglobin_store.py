"""Persistence for haemoglobin variant records and screenings.

Writes run their rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor. Eligibility,
labelling, and prevalence derive from the latest record per donor
on read, so a corrected pattern re-reads consistently instead of
stranding a stored verdict beside a superseded record.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline import haemoglobin as hb
from veinline.donors import Donor, Sex
from veinline.records import Noted
from veinline.repository import Repository
from veinline.timeutil import utc_now
from veinline.validation import require_identifier, validate_page


@dataclass(frozen=True)
class ScreeningRecord(Noted):
    """One recorded screening decision for one donor."""

    screening_id: str
    donor_id: str  # donor screened
    screened_on: date
    step: hb.ScreeningStep
    mentzer_index: Fraction
    mentzer_reading: hb.MentzerReading
    suggested_variant: hb.HbVariant | None
    reasons: tuple[str, ...]
    next_tests: tuple[str, ...]  # ordered follow-up tests
    actor: str

    @property
    def action_needed(self) -> bool:
        decision = hb.ScreeningDecision(self.step, self.mentzer_index,
                                        self.mentzer_reading, self.suggested_variant,
                                        self.reasons, self.next_tests)
        return decision.action_needed


class HaemoglobinStore(Repository):
    """Variant records, screenings, summaries, sickle-negative stock."""

    def _require_donor(self, donor_id: str) -> Donor:
        return self._store.get_donor(donor_id.strip())

    def get_record(self, record_id: str) -> hb.VariantRecord:
        return self._get("haemoglobin_variant_records", record_id.strip(),
                         "haemoglobin_record_not_found", hb.VariantRecord)

    def record_variant(self, record: hb.VariantRecord, *, actor: str,
                       today: date | None = None) -> hb.VariantRecord:
        """Record one confirmed pattern for a registered donor."""
        with self._write(actor) as recorder:
            self._require_donor(record.donor_id)
            stored = hb.validate_record(replace(record, recorded_by=recorder),
                                        today=today or utc_now().date())
            self._require_new("haemoglobin_variant_records", stored.record_id,
                              "duplicate_haemoglobin_record")
            self._insert("haemoglobin_variant_records", stored)
            eligibility = hb.variant_eligibility(
                stored.variant, haemoglobin_g_dl=stored.indices.haemoglobin_g_dl)
            self._audit_event(
                recorder, "haemoglobin_variant.record", stored.record_id,
                f"{stored.donor_id} {stored.variant.label} by {stored.method.value} "
                f"tested {stored.tested_on.isoformat()} Mentzer "
                f"{stored.mentzer_index} eligible={eligibility.eligible}")
        return stored

    def history(self, donor_id: str, *, limit: int = 100,
                offset: int = 0) -> tuple[hb.VariantRecord, ...]:
        """One donor's confirmed patterns, oldest first."""
        self._require_donor(donor_id)
        return self._page("haemoglobin_variant_records", {"donor_id": donor_id.strip()},
                          "tested_on, record_id", hb.VariantRecord,
                          limit=limit, offset=offset)

    def latest(self, donor_id: str) -> hb.VariantRecord | None:
        """The donor's current pattern: newest record wins."""
        self._require_donor(donor_id)
        found = self._page("haemoglobin_variant_records", {"donor_id": donor_id.strip()},
                           "tested_on DESC, record_id DESC", hb.VariantRecord,
                           limit=1, offset=0)
        return found[0] if found else None

    def screen_donor(self, screening_id: str, donor_id: str,
                     indices: hb.RedCellIndices, *, actor: str,
                     screened_on: date | None = None,
                     ferritin_ng_ml: Fraction | None = None,
                     hplc: hb.HplcFractions | None = None,
                     use_confirmed: bool = True,
                     notes: str = "") -> ScreeningRecord:
        """Run the screening algorithm and record its decision.

        A donor with a confirmed pattern screens as confirmed (or
        referred, for disease) unless ``use_confirmed`` is off --
        re-screening a known trait carrier from indices alone would
        manufacture HPLC work the record already answers.
        """
        on = screened_on or utc_now().date()
        with self._write(actor) as recorder:
            self._require_donor(donor_id)
            latest = self.latest(donor_id) if use_confirmed else None
            decision = hb.screen_donor(
                indices, ferritin_ng_ml=ferritin_ng_ml, hplc=hplc,
                confirmed=latest.variant if latest else None)
            stored = ScreeningRecord(
                require_identifier(screening_id, "screening_id"),
                require_identifier(donor_id, "donor_id"), on, decision.step,
                decision.mentzer_index, decision.mentzer_reading,
                decision.suggested, decision.reasons, decision.next_tests,
                recorder, notes=notes.strip())
            self._require_new("haemoglobin_screenings", stored.screening_id,
                              "duplicate_haemoglobin_screening")
            self._insert("haemoglobin_screenings", stored)
            self._audit_event(
                recorder, "haemoglobin_screening.record", stored.screening_id,
                f"{stored.donor_id} {stored.step.value} Mentzer "
                f"{stored.mentzer_index} ({stored.mentzer_reading.value}) "
                f"next={','.join(stored.next_tests) or 'none'}")
        return stored

    def screenings(self, donor_id: str, *, limit: int = 100,
                   offset: int = 0) -> tuple[ScreeningRecord, ...]:
        self._require_donor(donor_id)
        return self._page("haemoglobin_screenings", {"donor_id": donor_id.strip()},
                          "screened_on, screening_id", ScreeningRecord,
                          limit=limit, offset=offset)

    def summary(self, donor_id: str) -> DonorVariantSummary:
        """Variant, eligibility, and labels for one donor."""
        donor = self._require_donor(donor_id)
        latest = self.latest(donor.donor_id)
        variant = latest.variant if latest else None
        eligibility = None
        if latest is not None:
            eligibility = hb.variant_eligibility(
                latest.variant, haemoglobin_g_dl=latest.indices.haemoglobin_g_dl,
                sex=donor.sex.value)
        screenings = self.screenings(donor.donor_id, limit=1000)
        return DonorVariantSummary(
            donor.donor_id, donor.sex, latest, eligibility,
            hb.unit_label(variant, hb.LabelPurpose.GENERAL),
            hb.unit_label(variant, hb.LabelPurpose.NEONATAL),
            hb.unit_label(variant, hb.LabelPurpose.EXCHANGE),
            len(self.history(donor.donor_id, limit=1000)), len(screenings),
            screenings[-1] if screenings else None)

    def prevalence_summary(self) -> PrevalenceSummary:
        """Exact prevalence over screened donors, latest pattern each."""
        screened = self._screened_donors()
        latest = self._latest_per_donor()
        if screened == 0:
            return PrevalenceSummary(0, 0, (), None)
        counts: dict[hb.HbVariant, int] = {}
        for record in latest:
            counts[record.variant] = counts.get(record.variant, 0) + 1
        return PrevalenceSummary(screened, len(latest),
                                 hb.prevalence(counts, screened),
                                 hb.carrier_rate(counts, screened))

    def sickle_negative_units(self, *, limit: int = 100,
                               offset: int = 0) -> tuple[SickleNegativeUnit, ...]:
        """Available red-cell units from confirmed HbAA donors, FEFO.

        Only the donor's latest pattern counts: a unit collected while
        a donor read AA but since corrected to AS must not list, which
        is why this joins the latest-per-donor set rather than any
        historical AA record. Trait and untested donors never list,
        however sickle-negative their pattern is in fact.
        """
        validate_page(limit, offset)
        rows = self._query(
            "SELECT unit.unit_id, donation.donor_id, unit.blood_group,"
            " unit.component_type, unit.status, unit.expires_at"
            " FROM component_units AS unit"
            " JOIN donations AS donation ON donation.donation_id = unit.donation_id"
            " JOIN haemoglobin_variant_records AS record"
            "  ON record.donor_id = donation.donor_id AND record.variant = 'aa'"
            " WHERE unit.status = 'available'"
            "  AND unit.component_type IN ('red_cells', 'whole_blood')"
            "  AND NOT EXISTS (SELECT 1 FROM haemoglobin_variant_records AS newer"
            "   WHERE newer.donor_id = record.donor_id"
            "   AND (newer.tested_on > record.tested_on"
            "    OR (newer.tested_on = record.tested_on"
            "     AND newer.record_id > record.record_id)))"
            " ORDER BY unit.expires_at, unit.unit_id LIMIT ? OFFSET ?",
            (limit, offset))
        label = hb.unit_label(hb.HbVariant.AA, hb.LabelPurpose.NEONATAL).label_text
        return tuple(SickleNegativeUnit(str(row["unit_id"]), str(row["donor_id"]),
                                        str(row["blood_group"]),
                                        str(row["component_type"]),
                                        str(row["status"]), str(row["expires_at"]),
                                        label) for row in rows)

    def _latest_per_donor(self) -> tuple[hb.VariantRecord, ...]:
        """Newest record per donor, donor order, for prevalence/labels."""
        return self._query_records(
            hb.VariantRecord,
            "SELECT * FROM haemoglobin_variant_records AS current"
            " WHERE NOT EXISTS (SELECT 1 FROM haemoglobin_variant_records AS newer"
            "  WHERE newer.donor_id = current.donor_id"
            "  AND (newer.tested_on > current.tested_on"
            "   OR (newer.tested_on = current.tested_on"
            "    AND newer.record_id > current.record_id)))"
            " ORDER BY current.donor_id")

    def _screened_donors(self) -> int:
        """Distinct donors screened or recorded: prevalence denominator."""
        return self._count(
            "SELECT COUNT(*) FROM (SELECT donor_id FROM haemoglobin_screenings"
            " UNION SELECT donor_id FROM haemoglobin_variant_records)")


@dataclass(frozen=True)
class DonorVariantSummary:
    """One donor's variant picture, derived from records on read."""

    donor_id: str
    sex: Sex  # drives the haemoglobin floor
    latest: hb.VariantRecord | None
    eligibility: hb.VariantEligibility | None
    general_label: hb.LabelDecision
    neonatal_label: hb.LabelDecision
    exchange_label: hb.LabelDecision
    record_count: int
    screening_count: int  # recorded screening decisions
    latest_screening: ScreeningRecord | None

    @property
    def variant(self) -> hb.HbVariant | None:
        return self.latest.variant if self.latest else None

    @property
    def action_needed(self) -> bool:
        """Variant present, ineligible, or screening still open."""
        if self.eligibility is not None and not self.eligibility.eligible:
            return True
        if self.variant is not None and self.variant is not hb.HbVariant.AA:
            return True
        return bool(self.latest_screening and self.latest_screening.action_needed
                    and self.latest is None)


@dataclass(frozen=True)
class PrevalenceSummary:
    screened_donors: int
    recorded_donors: int
    rates: tuple[hb.PrevalenceRate, ...]
    carrier_rate: Fraction | None


@dataclass(frozen=True)
class SickleNegativeUnit:
    """An available unit labelled sickle-negative for strict use."""

    unit_id: str
    donor_id: str  # confirmed HbAA donor
    blood_group: str
    component_type: str
    status: str
    expires_at: str
    label_text: str
