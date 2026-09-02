"""Schema migrations 73 to 78 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations import builders as _b
from veinline.migrations.builders import (
    _ACTOR,
    _NOTES,
    _blank_texts,
    _flags,
    _index,
    _int,
    _ints,
    _migration,
    _optional_texts,
    _pk,
    _ref,
    _table,
    _texts,
)

_GROUPS = "('O-', 'O+', 'A-', 'A+', 'B-', 'B+', 'AB-', 'AB+')"
_GRADES = "anti_a anti_b anti_d anti_a1 anti_ab a1_cells b_cells o_cells autocontrol"

PART: tuple[tuple[int, str], ...] = (
    (
        73,
        _migration(
            # ABO/Rh discrepancy resolution: one row per discrepant
            # grouping with every forward/reverse grade and the
            # context that ranks causes, and one per resolution step.
            # Classification, causes and component selection derive
            # live from these rows; the assigned group is stored only
            # once a step or historical agreement resolves the case.
            _table(
                "discrepancy_cases",
                _pk("case_id"),
                _texts("patient_ref sample_id opened_at priority status mixed_field"),
                _int("age_years"),
                _ints(_GRADES),
                _optional_texts("historical_group assigned_group resolved_at closed_at"),
                _flags("recent_transfusion hsct hypogammaglobulinaemia"
                       " paraproteinaemia sepsis_or_malignancy"),
                _blank_texts("resolution_basis"),
                _ACTOR,
                _NOTES,
                "CHECK (priority IN ('urgent', 'routine'))",
                "CHECK (status IN ('open', 'investigating', 'resolved',"
                " 'closed', 'cancelled'))",
                "CHECK (age_years BETWEEN 0 AND 130)",
                "CHECK (" + " AND ".join(f"{name} BETWEEN 0 AND 4"
                                          for name in _GRADES.split()) + ")",
                f"CHECK (historical_group IS NULL OR historical_group IN {_GROUPS})",
                f"CHECK (assigned_group IS NULL OR assigned_group IN {_GROUPS})",
                "CHECK (recent_transfusion IN (0, 1) AND hsct IN (0, 1)"
                " AND hypogammaglobulinaemia IN (0, 1)"
                " AND paraproteinaemia IN (0, 1)"
                " AND sepsis_or_malignancy IN (0, 1))",
                "CHECK (resolved_at IS NULL OR resolved_at >= opened_at)",
                "CHECK (closed_at IS NULL OR closed_at >= opened_at)",
            ),
            _index("discrepancy_cases_patient_idx", "discrepancy_cases",
                   "patient_ref, opened_at, case_id"),
            _index("discrepancy_cases_status_idx", "discrepancy_cases",
                   "status, opened_at, case_id"),
            _table(
                "discrepancy_steps",
                _pk("step_id"),
                _ref("case_id", "discrepancy_cases", "case_id"),
                _texts("kind finding performed_at"),
                _optional_texts("suggested_group"),
                _ACTOR,
                _NOTES,
                "CHECK (kind IN ('historical_group_check', 'repeat_washed_cells',"
                " 'room_temperature_incubation', 'lectin_anti_a1', 'lectin_anti_h',"
                " 'secretor_saliva', 'genotyping_referral'))",
                "CHECK (finding IN ('concordant_repeat', 'subgroup_confirmed',"
                " 'acquired_b_confirmed', 'cold_autoantibody_confirmed',"
                " 'rouleaux_confirmed', 'chimerism_confirmed',"
                " 'antibody_deficiency_confirmed', 'historical_confirmed',"
                " 'genotype_confirmed', 'inconclusive'))",
                f"CHECK (suggested_group IS NULL OR suggested_group IN {_GROUPS})",
                "UNIQUE (case_id, kind)",
            ),
            _index("discrepancy_steps_case_idx", "discrepancy_steps",
                   "case_id, performed_at, step_id"),
        ),
    ),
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
