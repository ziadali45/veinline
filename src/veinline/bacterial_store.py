"""Persistence for platelet bacterial screening.

The verdict is always recomputed live from the stored events, so a
confirmatory repeat recorded late reclassifies the sample and moves
every sibling disposition in the same transaction -- a sibling
quarantined on the first signal is released by a false-positive
classification without anyone editing it by hand. The sample row
carries only current standing for listing. Every write audits in its
transaction and requires an actor; the summary loads samples and
events in two queries and groups in memory, never one query per
sample.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from itertools import groupby

from veinline import bacterial as bac
from veinline.failures import block
from veinline.repository import Repository
from veinline.validation import validate_page


class BacterialStore(Repository):
    """Screening samples, culture events and sibling dispositions."""

    def record_sample(self, sample: bac.ScreeningSample, *, at: datetime,
                      actor: str) -> bac.ScreeningSample:
        with self._write(actor, at) as recorder:
            checked = bac.validate_sample(replace(sample, actor=recorder))
            if checked.status is not bac.SampleStatus.INCUBATING:
                block("a new screening sample starts incubating",
                      "bacterial_sample_not_incubating")
            self._require_new("bacterial_samples", checked.sample_id,
                              "duplicate_bacterial_sample")
            if self._exists("SELECT 1 FROM bacterial_samples WHERE unit_id = ?",
                            (checked.unit_id,)):
                block(f"unit {checked.unit_id} already has a screening sample",
                      "duplicate_bacterial_unit")
            self._insert("bacterial_samples", checked)
            self._audit_event(recorder, "bacterial.sample", checked.sample_id,
                              f"{checked.unit_kind.value} unit {checked.unit_id} "
                              f"{checked.total_volume_ml}ml {checked.bottles.value}")
        return checked

    def get_sample(self, sample_id: str) -> bac.ScreeningSample:
        return self._get("bacterial_samples", sample_id.strip(),
                         "bacterial_sample_not_found", bac.ScreeningSample)

    def list_samples(self, *, status: bac.SampleStatus | None = None,
                     unit_id: str | None = None, donation_id: str | None = None,
                     limit: int = 100, offset: int = 0) -> tuple[bac.ScreeningSample, ...]:
        validate_page(limit, offset)
        return self._page("bacterial_samples",
                          {"status": status, "unit_id": unit_id.strip() if unit_id else None,
                           "donation_id": donation_id.strip() if donation_id else None},
                          "inoculated_at, sample_id", bac.ScreeningSample,
                          limit=limit, offset=offset)

    def events(self, sample_id: str) -> tuple[bac.CultureEvent, ...]:
        self.get_sample(sample_id)
        return self._query_records(bac.CultureEvent, "SELECT * FROM bacterial_events"
                                   " WHERE sample_id = ? ORDER BY occurred_at, event_id",
                                   (sample_id.strip(),))  # one sample, in culture order

    def siblings(self, sample_id: str) -> tuple[bac.SiblingUnit, ...]:
        self.get_sample(sample_id)
        return self._query_records(bac.SiblingUnit, "SELECT * FROM bacterial_siblings"
                                   " WHERE sample_id = ? ORDER BY unit_id",
                                   (sample_id.strip(),))

    def add_sibling(self, sibling: bac.SiblingUnit, *, at: datetime,
                    actor: str) -> bac.SiblingUnit:
        with self._write(actor, at) as recorder:
            sample = self.get_sample(sibling.sample_id)
            checked = bac.validate_sibling(replace(sibling, actor=recorder))
            if checked.donation_id != sample.donation_id:
                block("a sibling must come from the sampled donation",
                      "bacterial_sibling_donation_mismatch")
            if checked.unit_id == sample.unit_id:
                block("the sampled unit is not its own sibling", "bacterial_sibling_is_unit")
            if self._exists("SELECT 1 FROM bacterial_siblings WHERE sample_id = ?"
                            " AND unit_id = ?", (checked.sample_id, checked.unit_id)):
                block(f"sibling {checked.unit_id} already recorded",
                      "duplicate_bacterial_sibling")
            # A sibling registered after a positive inherits the
            # standing disposition at once, never a quiet none.
            judged = bac.assess(sample, self.events(sample.sample_id), (checked,), at=at)
            checked = replace(checked, disposition=judged.sibling_actions[0].disposition)
            self._insert("bacterial_siblings", checked)
            self._audit_event(recorder, "bacterial.sibling", checked.sample_id,
                              f"{checked.unit_id} {checked.state.value} "
                              f"-> {checked.disposition.value}")
        return checked

    def _sync(self, sample: bac.ScreeningSample, events: tuple[bac.CultureEvent, ...],
              siblings: tuple[bac.SiblingUnit, ...], *, at: datetime,
              recorder: str) -> bac.Assessment:
        """Persist the live verdict: sample standing and sibling actions."""
        judged = bac.assess(sample, events, siblings, at=at)
        self._update("bacterial_samples", sample.sample_id,
                     {"status": judged.status.value,
                      "classification": judged.classification.value})
        for action in judged.sibling_actions:
            self._execute("UPDATE bacterial_siblings SET disposition = ? WHERE sample_id = ?"
                          " AND unit_id = ?",
                          (action.disposition.value, sample.sample_id, action.unit_id))
        if judged.status.needs_attention or judged.classification in {
                bac.Classification.FALSE_POSITIVE, bac.Classification.INDETERMINATE}:
            self._audit_event(recorder, "bacterial.disposition", sample.sample_id,
                              f"{judged.status.value} {judged.classification.value} "
                              f"unit {judged.unit_disposition.value}; siblings "
                              + ", ".join(f"{a.unit_id}:{a.disposition.value}"
                                          for a in judged.sibling_actions))
        return judged

    def add_event(self, event: bac.CultureEvent, *, at: datetime,
                  actor: str) -> bac.CultureEvent:
        """Record one culture event and move every disposition with it."""
        with self._write(actor, at) as recorder:
            sample = self.get_sample(event.sample_id)
            checked = bac.validate_event(replace(event, actor=recorder))
            self._require_new("bacterial_events", checked.event_id,
                              "duplicate_bacterial_event")
            events = (*self.events(sample.sample_id), checked)
            # Judging before inserting refuses an out-of-sequence
            # event with nothing written; the insert then cannot
            # leave a verdict the domain would reject.
            bac.assess(sample, events, at=max(at, checked.occurred_at))
            self._insert("bacterial_events", checked)
            self._audit_event(recorder, "bacterial.event", checked.sample_id,
                              f"{checked.kind.value} {checked.bottle.value} "
                              f"{checked.organism or checked.gram_result}".rstrip())
            self._sync(sample, events, self.siblings(sample.sample_id),
                       at=max(at, checked.occurred_at), recorder=recorder)
        return checked

    def link_patient(self, sample_id: str, patient_organism: str, *, at: datetime,
                     actor: str) -> bac.Assessment:
        """Record that the unit was transfused and what grew in the patient.

        The same organism in patient and unit is the definitive
        true-positive, so linking reclassifies and re-dispositions
        siblings in the same transaction.
        """
        with self._write(actor, at) as recorder:
            sample = self.get_sample(sample_id)
            organism = bac.normalise_organism(patient_organism)
            updated = bac.validate_sample(replace(
                sample, patient_organism=organism, transfused=True, actor=recorder))
            self._update("bacterial_samples", sample.sample_id,
                         {"patient_organism": organism, "transfused": 1})
            self._audit_event(recorder, "bacterial.patient", sample.sample_id,
                              f"transfused; patient organism {organism}")
            return self._sync(updated, self.events(sample.sample_id),
                              self.siblings(sample.sample_id), at=at, recorder=recorder)

    def assessment(self, sample_id: str, *, at: datetime) -> bac.Assessment:
        sample = self.get_sample(sample_id)
        return bac.assess(sample, self.events(sample_id), self.siblings(sample_id), at=at)

    def summary(self) -> bac.ContaminationSummary:
        """Contamination rates over every sample, in two queries."""
        samples = self._query_records(bac.ScreeningSample,
                                      "SELECT * FROM bacterial_samples ORDER BY sample_id")
        events = self._query_records(bac.CultureEvent, "SELECT * FROM bacterial_events"
                                     " ORDER BY sample_id, occurred_at, event_id")
        grouped = {sample_id: tuple(group)
                   for sample_id, group in groupby(events, key=lambda event: event.sample_id)}
        return bac.contamination_summary(
            tuple((sample, grouped.get(sample.sample_id, ())) for sample in samples))
