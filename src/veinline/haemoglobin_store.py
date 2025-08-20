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
from veinline.repository import Repository
from veinline.timeutil import utc_now
from veinline.validation import require_identifier


@dataclass(frozen=True)
class ScreeningRecord:
    """One recorded screening decision for one donor."""

    screening_id: str
    donor_id: str
    screened_on: date
    step: hb.ScreeningStep
    mentzer_index: Fraction
    mentzer_reading: hb.MentzerReading
    suggested_variant: hb.HbVariant | None
    reasons: tuple[str, ...]
    next_tests: tuple[str, ...]
    actor: str
    notes: str = ""

    @property
    def action_needed(self) -> bool:
        return self.step is not hb.ScreeningStep.NO_FURTHER_ACTION


class HaemoglobinStore(Repository):
    """Variant records, screenings, summaries, sickle-negative stock."""

    def get_record(self, record_id: str) -> hb.VariantRecord:
        return self._get("haemoglobin_variant_records", record_id.strip(),
                         "haemoglobin_record_not_found", hb.VariantRecord)

    def record_variant(self, record: hb.VariantRecord, *, actor: str,
                       today: date | None = None) -> hb.VariantRecord:
        """Record one confirmed pattern for a registered donor."""
        with self._write(actor) as recorder:
            self._store.get_donor(record.donor_id.strip())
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
        self._store.get_donor(donor_id.strip())
        return self._page("haemoglobin_variant_records", {"donor_id": donor_id.strip()},
                          "tested_on, record_id", hb.VariantRecord,
                          limit=limit, offset=offset)

    def latest(self, donor_id: str) -> hb.VariantRecord | None:
        """The donor's current pattern: newest record wins."""
        self._store.get_donor(donor_id.strip())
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
            self._store.get_donor(donor_id.strip())
            latest = self.latest(donor_id) if use_confirmed else None
            decision = hb.screen_donor(
                indices, ferritin_ng_ml=ferritin_ng_ml, hplc=hplc,
                confirmed=latest.variant if latest else None)
            stored = ScreeningRecord(
                require_identifier(screening_id, "screening_id"),
                require_identifier(donor_id, "donor_id"), on, decision.step,
                decision.mentzer_index, decision.mentzer_reading,
                decision.suggested, decision.reasons, decision.next_tests,
                recorder, notes.strip())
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
        self._store.get_donor(donor_id.strip())
        return self._page("haemoglobin_screenings", {"donor_id": donor_id.strip()},
                          "screened_on, screening_id", ScreeningRecord,
                          limit=limit, offset=offset)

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

