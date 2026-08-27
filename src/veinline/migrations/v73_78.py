"""Schema migrations 73 to 78 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations import builders as _b

PART: tuple[tuple[int, str], ...] = (
    (
        74,
        _b._migration(
            # Platelet bacterial screening: one row per sampled unit
            # or pool, one per culture event over its incubation, and
            # one per sibling component from the same donation whose
            # disposition a positive signal may change. Verdicts
            # (negative-to-date release, classification, shelf-life
            # extension, contamination rate) derive live from these
            # rows; the sample row carries only current standing.
            _b._table(
                "bacterial_samples",
                _b._pk("sample_id"),
                _b._texts("unit_id donation_id unit_kind collected_at sampled_at"
                          " inoculated_at status classification"),
                _b._ints("aerobic_volume_ml anaerobic_volume_ml incubation_temp_tenths_c"),
                _b._blank_texts("patient_organism"),
                _b._flag("transfused"),
                _b._ACTOR, _b._NOTES,
                "CHECK (unit_kind IN ('apheresis', 'pool', 'whole_blood_derived'))",
                "CHECK (status IN ('incubating', 'negative_to_date', 'positive',"
                " 'confirmed_positive', 'false_positive', 'final_negative'))",
                "CHECK (classification IN ('pending', 'true_positive',"
                " 'false_positive', 'indeterminate', 'not_applicable'))",
                "CHECK (aerobic_volume_ml BETWEEN 4 AND 10)",
                "CHECK (anaerobic_volume_ml BETWEEN 0 AND 10)",
                "CHECK (incubation_temp_tenths_c BETWEEN 340 AND 380)",
                "CHECK (transfused IN (0, 1))",
                "CHECK (collected_at < sampled_at AND sampled_at <= inoculated_at)",
            ),
            _b._index("bacterial_samples_unit_idx", "bacterial_samples",
                      "unit_id, inoculated_at, sample_id"),
            _b._index("bacterial_samples_status_idx", "bacterial_samples",
                      "status, inoculated_at, sample_id"),
            _b._table(
                "bacterial_events",
                _b._pk("event_id"),
                _b._ref("sample_id", "bacterial_samples", "sample_id"),
                _b._texts("kind bottle occurred_at"),
                _b._blank_texts("organism gram_result"),
                _b._ACTOR, _b._NOTES,
                "CHECK (kind IN ('negative_to_date', 'positive_signal', 'gram_stain',"
                " 'organism_identified', 'confirmatory_positive',"
                " 'confirmatory_negative', 'final_negative'))",
                "CHECK (bottle IN ('aerobic', 'anaerobic', 'both', 'none'))",
                "CHECK (gram_result IN ('', 'gram_positive_cocci', 'gram_positive_rods',"
                " 'gram_negative_rods', 'gram_negative_cocci', 'yeast',"
                " 'no_organisms_seen'))",
            ),
            _b._index("bacterial_events_sample_idx", "bacterial_events",
                      "sample_id, occurred_at, event_id"),
            _b._table(
                "bacterial_siblings",
                _b._ref("sample_id", "bacterial_samples", "sample_id"),
                _b._texts("unit_id donation_id state disposition"),
                _b._blank_texts("hospital_id"),
                _b._ACTOR, _b._NOTES,
                _b._composite_pk("sample_id", "unit_id"),
                "CHECK (state IN ('in_stock', 'issued', 'transfused', 'discarded', 'expired'))",
                "CHECK (disposition IN ('none', 'quarantine', 'discard', 'recall_notice',"
                " 'lookback_referral', 'release', 'no_action'))",
            ),
            _b._index("bacterial_siblings_donation_idx", "bacterial_siblings",
                      "donation_id, unit_id"),
        ),
    ),
)
