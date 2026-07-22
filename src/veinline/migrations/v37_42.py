"""Schema migrations 37 to 42 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONATION_REF,
    _DONOR_REF,
    _NOTES,
    _UNIT_REF,
    _VOLUME_ML,
    _composite_pk,
    _flag,
    _index,
    _ints,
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
        37,
        _migration(
            # Blood wastage events: one root-caused loss per unit.
            # Component, group, volume, and site are copied from the
            # unit at recording time so the event still describes
            # the loss after the unit row moves on; cost is integer
            # minor units, never REAL.
            _table(
                "wastage_events",
                _pk("event_id"),
                _UNIT_REF,
                _texts("component_type blood_group"),
                _optional_ref("location_id", "storage_locations", "location_id"),
                _texts("reason wasted_at recorded_by"),
                _VOLUME_ML,
                "unit_cost_minor INTEGER NOT NULL CHECK (unit_cost_minor >= 0)",
                _NOTES,
                "UNIQUE (unit_id)",
            ),
            _index("wastage_events_wasted_idx", "wastage_events",
                   "wasted_at, event_id"),
            _index("wastage_events_cell_idx", "wastage_events",
                   "component_type, blood_group, wasted_at"),
            _index("wastage_events_reason_idx", "wastage_events",
                   "reason, wasted_at"),
            _index("wastage_events_site_idx", "wastage_events",
                   "location_id, wasted_at"),
        ),
    ),
    (
        38,
        _migration(
            # Transfusion reaction workups: one reaction per report,
            # linked to the patient reference and the unit (and the
            # transfusion record when known). Grade/imputability are
            # the derived verdicts stored at report time; evidence is
            # JSON codes. Vitals are one row per phase, workup items
            # one row per completed checklist test.
            _table(
                "transfusion_reactions",
                _pk("reaction_id"),
                _texts("patient_ref"),
                _UNIT_REF,
                _optional_ref("transfusion_id", "transfusions", "transfusion_id"),
                _texts("reaction_type onset_at reported_at"),
                "onset_minutes INTEGER NOT NULL CHECK (onset_minutes >= 0)",
                _texts("grade imputability alternative_cause symptoms"),
                _text_default("evidence", "[]"),
                _NOTES,
                _text_default("recorded_by", ""),
            ),
            _index("transfusion_reactions_patient_idx", "transfusion_reactions",
                   "patient_ref, onset_at"),
            _index("transfusion_reactions_unit_idx", "transfusion_reactions",
                   "unit_id, onset_at"),
            _index("transfusion_reactions_type_idx", "transfusion_reactions",
                   "reaction_type, onset_at"),
            _table(
                "reaction_vitals",
                _ref("reaction_id", "transfusion_reactions", "reaction_id"),
                _text("phase"),
                _ints("temp_tenths systolic diastolic pulse resp_rate spo2"),
                _composite_pk("reaction_id", "phase"),
            ),
            _table(
                "reaction_workup_items",
                _ref("reaction_id", "transfusion_reactions", "reaction_id"),
                _texts("test_code completed_at"),
                _text_default("result", ""),
                _composite_pk("reaction_id", "test_code"),
            ),
            _index("reaction_workup_items_reaction_idx", "reaction_workup_items",
                   "reaction_id, completed_at"),
        ),
    ),
    (
        39,
        _migration(
            # Donor infectious screening algorithm: recorded panel
            # evaluations per donation (marker outcomes as recorded,
            # repeats comma-joined, state/disposition derived at
            # write time) and NAT minipools with member donations and
            # their individual resolution outcomes.
            _table(
                "screening_algo_evaluations",
                _pk("evaluation_id"),
                _DONATION_REF,
                _texts("evaluated_at decision"),
                _ACTOR,
                _NOTES,
            ),
            _index("screening_algo_evaluations_donation_idx",
                   "screening_algo_evaluations", "donation_id, evaluated_at"),
            _table(
                "screening_algo_marker_results",
                _ref("evaluation_id", "screening_algo_evaluations", "evaluation_id"),
                _texts("marker initial state disposition"),
                _text_default("repeats", ""),
                _optional_text("confirmatory"),
                _composite_pk("evaluation_id", "marker"),
            ),
            _index("screening_algo_marker_results_marker_idx",
                   "screening_algo_marker_results", "marker, state"),
            _table(
                "screening_algo_pools",
                _pk("pool_id"),
                _texts("marker outcome recorded_at"),
                _ACTOR,
                _NOTES,
            ),
            _index("screening_algo_pools_marker_idx", "screening_algo_pools",
                   "marker, recorded_at"),
            _table(
                "screening_algo_pool_members",
                _ref("pool_id", "screening_algo_pools", "pool_id"),
                _DONATION_REF,
                "position INTEGER NOT NULL CHECK (position >= 1)",
                _optional_text("individual_outcome"),
                _text("disposition"),
                _composite_pk("pool_id", "donation_id"),
                "UNIQUE (pool_id, position)",
            ),
            _index("screening_algo_pool_members_donation_idx",
                   "screening_algo_pool_members", "donation_id, disposition"),
        ),
    ),
    (
        40,
        _migration(
            # Haemoglobin variants: one confirmed pattern per record
            # with its exact indices/fractions as text (Fractions,
            # never floats), plus recorded screening decisions whose
            # distinct donors are the prevalence denominator.
            _table(
                "haemoglobin_variant_records",
                _pk("record_id"),
                _DONOR_REF,
                _texts("variant tested_on method"),
                _texts("mcv_fl mch_pg mchc_g_dl rbc_10e12_l"),
                _texts("haemoglobin_g_dl haematocrit_pct"),
                _texts("hba2_pct hbf_pct variant_pct recorded_by"),
                _NOTES,
            ),
            _index("haemoglobin_records_donor_idx",
                   "haemoglobin_variant_records", "donor_id, tested_on, record_id"),
            _index("haemoglobin_records_variant_idx",
                   "haemoglobin_variant_records", "variant, tested_on"),
            _table(
                "haemoglobin_screenings",
                _pk("screening_id"),
                _DONOR_REF,
                _texts("screened_on step mentzer_index mentzer_reading"),
                _optional_text("suggested_variant"),
                _text_default("reasons", "[]"),
                _text_default("next_tests", "[]"),
                _ACTOR,
                _NOTES,
            ),
            _index("haemoglobin_screenings_donor_idx",
                   "haemoglobin_screenings", "donor_id, screened_on, screening_id"),
            _index("haemoglobin_screenings_step_idx",
                   "haemoglobin_screenings", "step, screened_on"),
        ),
    ),
    (
        41,
        _migration(
            # Inventory optimisation: recorded par policies per cell
            # (demand mean/variance and service level as exact
            # fraction text, never REAL) and simulation runs replayed
            # against a policy, rates likewise exact or NULL.
            _table(
                "inventory_opt_policies",
                _pk("policy_id"),
                _texts("component_type blood_group"),
                _ints("lead_days review_days history_days"),
                _texts("service_level mean_daily variance_daily"),
                _ints("safety_stock reorder_point order_up_to available_units"),
                _flag("below_par"),
                _texts("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (lead_days >= 0 AND review_days >= 1 AND history_days >= 1)",
                "CHECK (safety_stock >= 0 AND reorder_point >= 0 AND order_up_to >= 0)",
            ),
            _index("inventory_opt_policies_cell_idx", "inventory_opt_policies",
                   "component_type, blood_group, recorded_at"),
            _table(
                "inventory_opt_simulations",
                _pk("simulation_id"),
                _ref("policy_id", "inventory_opt_policies", "policy_id"),
                _ints("history_days opening_units shelf_life_days"),
                _ints("total_demand fulfilled_units unmet_units stockout_days"),
                _ints("wastage_units orders_placed units_ordered closing_units"),
                _optional_texts("fill_rate wastage_rate"),
                _texts("average_closing_units recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (history_days >= 1 AND shelf_life_days >= 1)",
                "CHECK (unmet_units >= 0 AND wastage_units >= 0)",
            ),
            _index("inventory_opt_simulations_policy_idx",
                   "inventory_opt_simulations", "policy_id, recorded_at"),
        ),
    ),
    (
        42,
        _migration(
            # Donor retention: a recorded travel band per donor,
            # frozen per-donor snapshots (factor points beside the
            # score), and reactivation campaigns with their ranked
            # targets, each target pointing at its snapshot.
            _table(
                "retention_profiles",
                "donor_id TEXT PRIMARY KEY REFERENCES donors (donor_id)",
                _texts("distance_band updated_at actor"),
                _NOTES,
            ),
            _table(
                "retention_snapshots",
                _pk("snapshot_id"),
                _DONOR_REF,
                _texts("as_of lifecycle_state"),
                "risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100)",
                "recency_points INTEGER NOT NULL CHECK (recency_points BETWEEN 0 AND 40)",
                "frequency_points INTEGER NOT NULL"
                " CHECK (frequency_points BETWEEN 0 AND 25)",
                "deferral_points INTEGER NOT NULL CHECK (deferral_points BETWEEN 0 AND 20)",
                "distance_points INTEGER NOT NULL CHECK (distance_points BETWEEN 0 AND 15)",
                _text("distance_band"),
                "donation_count INTEGER NOT NULL CHECK (donation_count >= 0)",
                "component_count INTEGER NOT NULL CHECK (component_count >= 0)",
                _optional_texts("first_donation_on last_donation_on"),
                "deferral_count INTEGER NOT NULL CHECK (deferral_count >= 0)",
                _texts("actor created_at"),
                _NOTES,
                "CHECK (risk_score = recency_points + frequency_points"
                " + deferral_points + distance_points)",
            ),
            _index("retention_snapshots_donor_idx", "retention_snapshots",
                   "donor_id, as_of"),
            _index("retention_snapshots_state_idx", "retention_snapshots",
                   "lifecycle_state, as_of, risk_score"),
            _table(
                "reactivation_campaigns",
                _pk("campaign_id"),
                _texts("name as_of"),
                "min_score INTEGER NOT NULL CHECK (min_score BETWEEN 0 AND 100)",
                "target_limit INTEGER NOT NULL CHECK (target_limit BETWEEN 1 AND 1000)",
                "target_count INTEGER NOT NULL CHECK (target_count >= 0)",
                _texts("created_by created_at"),
                _NOTES,
                "CHECK (target_count <= target_limit)",
            ),
            _index("reactivation_campaigns_as_of_idx", "reactivation_campaigns",
                   "as_of, campaign_id"),
            _table(
                "reactivation_targets",
                _ref("campaign_id", "reactivation_campaigns", "campaign_id"),
                _DONOR_REF,
                "target_rank INTEGER NOT NULL CHECK (target_rank >= 1)",
                "risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100)",
                _text("lifecycle_state"),
                _text_default("reason_codes", "[]"),
                _ref("snapshot_id", "retention_snapshots", "snapshot_id"),
                _composite_pk("campaign_id", "donor_id"),
                "UNIQUE (campaign_id, target_rank)",
                "UNIQUE (snapshot_id)",
            ),
            _index("reactivation_targets_donor_idx", "reactivation_targets",
                   "donor_id, campaign_id"),
        ),
    ),
)
