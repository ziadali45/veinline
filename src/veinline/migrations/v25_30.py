"""Schema migrations 25 to 30 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _DONOR_REF,
    _NOTES,
    _blank_texts,
    _composite_pk,
    _flag,
    _index,
    _migration,
    _optional_ref,
    _optional_text,
    _optional_texts,
    _pk,
    _ref,
    _table,
    _text,
    _text_default,
    _texts,
)

PART: tuple[tuple[int, str], ...] = (
    (
        25,
        _migration(
            # Clinical audit cycles: topics carry their criteria as
            # JSON text; cases keep an opaque ref plus the source
            # record sampled, findings judge one criterion each.
            _table(
                "audit_topics",
                _pk("topic_id"),
                _texts("kind title standard"),
                "target_percent INTEGER NOT NULL CHECK (target_percent BETWEEN 1 AND 100)",
                _text_default("criteria", "[]"),
            ),
            _index("audit_topics_kind_idx", "audit_topics", "kind, topic_id"),
            _table(
                "audit_cycles",
                _pk("cycle_id"),
                _ref("topic_id", "audit_topics", "topic_id"),
                _texts("period_start period_end sample_criteria sample_source"),
                "target_sample_size INTEGER NOT NULL CHECK (target_sample_size > 0)",
                _text("lead_auditor"),
                _optional_ref("hospital_id", "hospitals", "hospital_id"),
                _optional_ref("previous_cycle_id", "audit_cycles", "cycle_id"),
                _text_default("status", "planned"),
                _text_default("conclusion", ""),
                _optional_text("closed_at"),
            ),
            _index("audit_cycles_topic_idx", "audit_cycles", "topic_id, period_start"),
            _index("audit_cycles_status_idx", "audit_cycles", "status, period_end"),
            _table(
                "audit_cases",
                _pk("case_id"),
                _ref("cycle_id", "audit_cycles", "cycle_id"),
                _texts("case_ref assessed_by assessed_at"),
                _optional_text("source_record_id"),
                _NOTES,
                "UNIQUE (cycle_id, case_ref)",
            ),
            _index("audit_cases_cycle_idx", "audit_cases", "cycle_id, assessed_at"),
            _table(
                "audit_findings",
                _ref("case_id", "audit_cases", "case_id"),
                _texts("criterion outcome"),
                _text_default("evidence", ""),
                _composite_pk("case_id", "criterion"),
            ),
            _index("audit_findings_criterion_idx", "audit_findings", "criterion, outcome"),
            _table(
                "audit_action_plans",
                _pk("action_id"),
                _ref("cycle_id", "audit_cycles", "cycle_id"),
                _texts("description owner due_date"),
                _optional_text("criterion"),
                _optional_ref("capa_id", "capa_actions", "capa_id"),
                _optional_ref("nonconformance_id", "nonconformances", "nonconformance_id"),
                _text_default("status", "planned"),
            ),
            _index("audit_actions_cycle_idx", "audit_action_plans", "cycle_id, due_date"),
        ),
    ),
    (
        26,
        _migration(
            # Banked cord blood units: one row per unit, HLA alleles as
            # flat columns matching the domain record. Tank/position
            # are nullable (present exactly when cryopreserved) so the
            # unique pair never collides on unbanked units.
            _table(
                "cord_blood_units",
                _pk("unit_id"),
                _texts("collected_at collection_site"),
                "volume_ml INTEGER NOT NULL CHECK (volume_ml BETWEEN 10 AND 300)",
                "total_nucleated_cells INTEGER NOT NULL"
                " CHECK (total_nucleated_cells BETWEEN 10000000 AND 5000000000)",
                "cd34_cells INTEGER NOT NULL CHECK (cd34_cells BETWEEN 0 AND 50000000)",
                _texts("hla_a_one hla_a_two hla_b_one hla_b_two hla_dr_one hla_dr_two"),
                _text("blood_group"),
                _text_default("processing_status", "cryopreserved"),
                _text_default("status", "available"),
                _optional_texts("cryo_tank cryo_position reserved_for reserved_at"
                                " discard_reason"),
                _NOTES,
                "UNIQUE (cryo_tank, cryo_position)",
            ),
            _index("cord_units_search_idx", "cord_blood_units",
                   "status, processing_status, blood_group"),
            _index("cord_units_tank_idx", "cord_blood_units", "cryo_tank, cryo_position"),
        ),
    ),
    (
        27,
        _migration(
            # Therapeutic apheresis patients are opaque references;
            # weight is whole grams and haematocrit / prescription
            # multiples are exact fraction text, never REAL.
            _table(
                "therapeutic_patients",
                _pk("patient_ref"),
                _text("diagnosis"),
                "weight_grams INTEGER NOT NULL CHECK (weight_grams BETWEEN 5000 AND 300000)",
                _texts("haematocrit registered_at registered_by"),
                _NOTES,
            ),
            _index("therapeutic_patients_diagnosis_idx", "therapeutic_patients",
                   "diagnosis, patient_ref"),
            _table(
                "therapeutic_courses",
                _pk("course_id"),
                _ref("patient_ref", "therapeutic_patients", "patient_ref"),
                _text("procedure"),
                "planned_sessions INTEGER NOT NULL CHECK (planned_sessions BETWEEN 1 AND 30)",
                "interval_days INTEGER NOT NULL CHECK (interval_days BETWEEN 1 AND 90)",
                _texts("starts_on replacement_kind plasma_volumes fraction_remaining"),
                _optional_text("blood_volumes"),
                _text_default("status", "active"),
                _optional_text("created_at"),
                _text("created_by"),
                _NOTES,
            ),
            _index("therapeutic_courses_patient_idx", "therapeutic_courses",
                   "patient_ref, status, starts_on"),
            _table(
                "therapeutic_sessions",
                _pk("session_id"),
                _ref("course_id", "therapeutic_courses", "course_id"),
                _ref("patient_ref", "therapeutic_patients", "patient_ref"),
                _ref("machine_id", "apheresis_machines", "machine_id"),
                "sequence INTEGER NOT NULL CHECK (sequence > 0)",
                _text("performed_at"),
                "processed_ml INTEGER NOT NULL CHECK (processed_ml > 0)",
                _text("replacement_kind"),
                "replacement_units INTEGER NOT NULL CHECK (replacement_units >= 0)",
                _texts("outcome recorded_by"),
                _NOTES,
                "UNIQUE (course_id, sequence)",
            ),
            _index("therapeutic_sessions_course_idx", "therapeutic_sessions",
                   "course_id, sequence"),
            _index("therapeutic_sessions_machine_idx", "therapeutic_sessions",
                   "machine_id, performed_at"),
            _table(
                "therapeutic_adverse_events",
                _pk("event_id"),
                _ref("session_id", "therapeutic_sessions", "session_id"),
                _texts("kind severity occurred_at action_taken recorded_by"),
                _NOTES,
            ),
            _index("therapeutic_adverse_session_idx", "therapeutic_adverse_events",
                   "session_id, occurred_at"),
        ),
    ),
    (
        28,
        _migration(
            # Donor iron management: ferritin is exact fraction text
            # of ng/mL, never REAL; advice dose is elemental iron mg.
            _table(
                "ferritin_results",
                _pk("result_id"),
                _DONOR_REF,
                _texts("ferritin_ng_ml assayed_on assay recorded_by"),
                _NOTES,
            ),
            _index("ferritin_results_donor_idx", "ferritin_results",
                   "donor_id, assayed_on, result_id"),
            _table(
                "iron_supplement_advice",
                _pk("advice_id"),
                _DONOR_REF,
                _texts("advised_on preparation"),
                "elemental_iron_mg INTEGER NOT NULL"
                " CHECK (elemental_iron_mg BETWEEN 0 AND 200)",
                "doses_per_week INTEGER NOT NULL CHECK (doses_per_week BETWEEN 0 AND 14)",
                "duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 0 AND 365)",
                _text("advised_by"),
                _optional_ref("based_on_result_id", "ferritin_results", "result_id"),
                _NOTES,
            ),
            _index("iron_advice_donor_idx", "iron_supplement_advice",
                   "donor_id, advised_on, advice_id"),
        ),
    ),
    (
        29,
        _migration(
            # Patient blood management: haemoglobin and ferritin are
            # exact fraction text (g/dL and ng/mL), never REAL; the
            # patient is an opaque hospital reference, as elsewhere.
            _table(
                "pbm_screenings",
                _pk("screening_id"),
                _texts("patient_ref sex procedure haemoglobin_g_dl screened_on recorded_by"),
                _optional_texts("ferritin_ng_ml surgery_on"),
                "weight_grams INTEGER CHECK (weight_grams BETWEEN 30000 AND 300000)",
                _NOTES,
            ),
            _index("pbm_screenings_patient_idx", "pbm_screenings",
                   "patient_ref, screened_on, screening_id"),
            _table(
                "pbm_plans",
                _pk("plan_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                _texts("planned_on iron_action iron_preparation"),
                "iron_dose_mg INTEGER NOT NULL CHECK (iron_dose_mg BETWEEN 0 AND 2000)",
                "iron_doses_per_week INTEGER NOT NULL"
                " CHECK (iron_doses_per_week BETWEEN 0 AND 14)",
                "iron_duration_days INTEGER NOT NULL"
                " CHECK (iron_duration_days BETWEEN 0 AND 180)",
                _text("txa_decision"),
                "txa_dose_mg INTEGER NOT NULL CHECK (txa_dose_mg BETWEEN 0 AND 2000)",
                _text("txa_contraindications"),
                _flag("salvage_planned"),
                _text("planned_by"),
                _NOTES,
            ),
            _index("pbm_plans_screening_idx", "pbm_plans",
                   "screening_id, planned_on, plan_id"),
            _table(
                "pbm_cell_salvage",
                _pk("salvage_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                "collected_ml INTEGER NOT NULL CHECK (collected_ml BETWEEN 0 AND 10000)",
                "processed_ml INTEGER NOT NULL CHECK (processed_ml BETWEEN 0 AND 10000)",
                "returned_ml INTEGER NOT NULL CHECK (returned_ml BETWEEN 0 AND 10000)",
                _texts("recorded_on recorded_by"),
                _NOTES,
            ),
            _index("pbm_salvage_screening_idx", "pbm_cell_salvage",
                   "screening_id, recorded_on, salvage_id"),
            _table(
                "pbm_transfusion_episodes",
                _pk("episode_id"),
                _ref("screening_id", "pbm_screenings", "screening_id"),
                _texts("transfused_on pre_transfusion_hb_g_dl"),
                "units_given INTEGER NOT NULL CHECK (units_given BETWEEN 1 AND 20)",
                _flag("reassessed_between_units"),
                _texts("exception recorded_by"),
                _optional_text("post_transfusion_hb_g_dl"),
                _NOTES,
            ),
            _index("pbm_episodes_screening_idx", "pbm_transfusion_episodes",
                   "screening_id, transfused_on, episode_id"),
        ),
    ),
    (
        30,
        _migration(
            # Massive transfusion protocol: shock index is exact
            # fraction text, never REAL; pack accounting counts are
            # per component with platelets in apheresis doses.
            _table(
                "mtp_activations",
                _pk("activation_id"),
                _texts("patient_ref mechanism"),
                "systolic_bp INTEGER NOT NULL CHECK (systolic_bp BETWEEN 30 AND 300)",
                "heart_rate INTEGER NOT NULL CHECK (heart_rate BETWEEN 20 AND 250)",
                _flag("fast_positive"),
                "abc_score INTEGER NOT NULL CHECK (abc_score BETWEEN 0 AND 4)",
                _text("shock_index"),
                _text_default("status", "active"),
                _texts("activated_at activated_by"),
                _text_default("override_reason", ""),
                _optional_text("deactivated_at"),
                *_blank_texts("deactivated_by deactivation_reason"),
                _NOTES,
            ),
            _index("mtp_activations_patient_idx", "mtp_activations",
                   "patient_ref, status, activated_at"),
            _table(
                "mtp_pack_issues",
                _pk("pack_id"),
                _ref("activation_id", "mtp_activations", "activation_id"),
                "pack_number INTEGER NOT NULL CHECK (pack_number BETWEEN 1 AND 20)",
                _texts("issued_at issued_by"),
                "rbc_issued INTEGER NOT NULL CHECK (rbc_issued BETWEEN 0 AND 30)",
                "plasma_issued INTEGER NOT NULL CHECK (plasma_issued BETWEEN 0 AND 30)",
                "platelet_doses_issued INTEGER NOT NULL"
                " CHECK (platelet_doses_issued BETWEEN 0 AND 30)",
                "rbc_transfused INTEGER NOT NULL CHECK (rbc_transfused BETWEEN 0 AND 30)",
                "plasma_transfused INTEGER NOT NULL"
                " CHECK (plasma_transfused BETWEEN 0 AND 30)",
                "platelet_doses_transfused INTEGER NOT NULL"
                " CHECK (platelet_doses_transfused BETWEEN 0 AND 30)",
                "rbc_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (rbc_returned BETWEEN 0 AND 30)",
                "plasma_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (plasma_returned BETWEEN 0 AND 30)",
                "platelet_doses_returned INTEGER NOT NULL DEFAULT 0"
                " CHECK (platelet_doses_returned BETWEEN 0 AND 30)",
                "rbc_wasted INTEGER NOT NULL DEFAULT 0 CHECK (rbc_wasted BETWEEN 0 AND 30)",
                "plasma_wasted INTEGER NOT NULL DEFAULT 0"
                " CHECK (plasma_wasted BETWEEN 0 AND 30)",
                "platelet_doses_wasted INTEGER NOT NULL DEFAULT 0"
                " CHECK (platelet_doses_wasted BETWEEN 0 AND 30)",
                _NOTES,
                "UNIQUE (activation_id, pack_number)",
            ),
            _index("mtp_packs_activation_idx", "mtp_pack_issues",
                   "activation_id, pack_number"),
        ),
    ),
)
