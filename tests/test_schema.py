import sqlite3

import pytest

from conftest import ACTOR, TODAY, make_donor
from veinline.store import Store


def table_names(store: Store) -> set[str]:
    rows = store.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def columns_of(store: Store, table: str) -> set[str]:
    return {str(row[1]) for row in store.query(f"PRAGMA table_info({table})")}


@pytest.mark.parametrize(("version", "tables"), [
    (2, {"collection_sessions", "donor_assessments", "donor_deferrals", "donations",
         "donor_reactions"}),
    (3, {"component_units", "component_parents"}),
    (4, {"test_results", "lookback_cases", "donor_antibodies"}),
    (5, {"storage_locations", "component_movements", "temperature_readings", "stock_targets"}),
    (6, {"hospitals", "hospital_orders", "order_lines"}),
    (7, {"allocations", "unit_antigen_results", "crossmatches"}),
    (8, {"issues", "issue_units", "shipments", "shipment_units", "custody_events",
         "shipment_temperatures", "unit_returns"}),
    (9, {"recipients", "transfusions"}),
    (10, {"donor_phenotypes", "donor_phenotype_results"}),
    (11, {"adverse_events", "recalls", "recall_units"}),
    (12, {"apheresis_machines", "apheresis_appointments"}),
    (13, {"nonconformances", "capa_actions", "quality_documents"}),
    (14, {"operators"}),
    (15, {"price_lists", "price_list_items", "contracts", "invoices", "invoice_lines"}),
    (16, {"campaigns", "invitations", "contact_preferences"}),
    (17, {"vehicles", "session_plans", "plan_crew", "plan_checklist", "plan_route_stops"}),
    (18, {"reagent_lots", "consumable_par_levels", "consumable_movements",
          "equipment", "equipment_checks"}),
    (19, {"qc_lots", "qc_runs"}),
    (20, {"donor_screenings", "screening_findings"}),
    (21, {"transfer_requests", "transfer_units", "site_stock_targets"}),
    (22, {"competency_definitions", "staff_members", "training_records",
          "competency_assessments"}),
    (23, {"neonatal_patients", "neonatal_unit_cmv", "neonatal_aliquot_sets",
          "neonatal_aliquots"}),
    (24, {"donor_genotypes", "donor_genotype_calls"}),
    (25, {"audit_topics", "audit_cycles", "audit_cases", "audit_findings",
          "audit_action_plans"}),
    (26, {"cord_blood_units"}),
    (27, {"therapeutic_patients", "therapeutic_courses", "therapeutic_sessions",
          "therapeutic_adverse_events"}),
    (28, {"ferritin_results", "iron_supplement_advice"}),
    (29, {"pbm_screenings", "pbm_plans", "pbm_cell_salvage",
          "pbm_transfusion_episodes"}),
    (30, {"mtp_activations", "mtp_pack_issues"}),
    (31, {"eqa_schemes", "eqa_distributions", "eqa_samples",
          "eqa_results", "eqa_corrective_links"}),
    (32, {"donor_notifications", "notification_attempts", "counselling_sessions",
          "partner_notification_tasks"}),
    (33, {"lab_samples", "lab_sample_transfers"}),
    (34, {"pathogen_treatments", "pathogen_quality_checks"}),
    (35, {"accreditation_standards", "accreditation_clauses",
          "accreditation_evidence", "accreditation_assessments",
          "accreditation_findings", "accreditation_actions"}),
    (36, {"hla_patient_typings", "hla_donor_typings",
          "hla_antibody_panels", "hla_cci_episodes"}),
    (37, {"wastage_events"}),
    (38, {"transfusion_reactions", "reaction_vitals",
          "reaction_workup_items"}),
    (39, {"screening_algo_evaluations", "screening_algo_marker_results",
          "screening_algo_pools", "screening_algo_pool_members"}),
    (40, {"haemoglobin_variant_records", "haemoglobin_screenings"}),
    (41, {"inventory_opt_policies", "inventory_opt_simulations"}),
    (42, {"retention_profiles", "retention_snapshots",
          "reactivation_campaigns", "reactivation_targets"}),
    (43, {"route_plans", "route_plan_stops"}),
    (44, {"exchange_plans", "exchange_sessions"}),
    (45, {"rare_donor_registrations", "frozen_rare_units",
          "rare_unit_events", "thaw_wash_checks",
          "international_rare_requests"}),
    (46, {"rosters", "roster_shifts", "roster_requirements",
          "roster_availability", "roster_assignments"}),
    (47, {"donor_safety_events", "donor_safety_followups"}),
    (48, {"forecast_adv_models", "forecast_adv_candidates"}),
    (49, {"appointment_session_plans", "donor_appointments",
          "appointment_reminders"}),
    (50, {"maintenance_schedules", "maintenance_completions",
          "breakdowns", "spare_parts", "spare_part_uses",
          "service_contracts"}),
    (51, {"audit_dataset_submissions", "audit_dataset_completeness"}),
    (52, {"iron_program_enrolments", "iron_program_dispensing"}),
    (53, {"cold_chain_qualifications", "cold_chain_checks",
          "cold_chain_mappings", "cold_chain_mapping_probes"}),
    (54, {"sla_definitions", "sla_measurements",
          "sla_measurement_urgency"}),
    (55, {"component_qc_samples", "component_qc_measurements"}),
    (56, {"eligibility_adv_assessments",
          "eligibility_adv_findings"}),
    (57, {"committee_meetings", "committee_actions"}),
    (58, {"donor_panel_members"}),
    (59, {"fractionation_pools", "fractionation_pool_members",
          "fractionation_shipments", "fractionation_yields",
          "fractionation_lookback_cases"}),
    (60, {"capacity_plans", "capacity_scenarios"}),
    (61, {"shortage_assessments", "shortage_actions"}),
    (62, {"recall_campaigns", "recall_campaign_outcomes"}),
    (63, {"threshold_decisions"}),
    (64, {"site_evaluations"}),
    (65, {"consent_grants", "consent_withdrawals"}),
    (66, {"remote_fridge_stock", "remote_issues"})])
def test_schema_tables_exist(store: Store, version: int, tables: set[str]) -> None:
    assert store.schema_version >= version
    assert tables <= table_names(store)


def insert_donation(store: Store, donor_id: str, volume_ml: int) -> None:
    store.execute("INSERT INTO donations (donation_id, donor_id, donation_type, blood_group,"
                  " collected_at, volume_ml) VALUES (?, ?, ?, ?, ?, ?)",
                  ("DON-1", donor_id, "whole_blood", "O-", "2026-12-24T09:30:00+00:00", volume_ml))


def test_donation_foreign_keys_are_enforced(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.transaction():
        insert_donation(store, "D-404", 450)


def test_donation_volume_check_constraint(store_with_donor: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store_with_donor.transaction():
        insert_donation(store_with_donor, "D-1", 0)
    assert store_with_donor.scalar("SELECT COUNT(*) FROM donations") == 0


def test_reopening_database_keeps_schema_and_data(store_with_donor: Store) -> None:
    path = store_with_donor.path
    version = store_with_donor.schema_version
    store_with_donor.close()
    with Store(path) as reopened:
        assert reopened.schema_version == version
        assert reopened.get_donor("D-1").full_name == "Ada Example"
        reopened.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
        assert reopened.count_donors() == 2


def test_component_and_order_columns_exist(store: Store) -> None:
    assert {"unit_id", "donation_id", "parent_unit_id", "expires_at",
            "location_id"} <= columns_of(store, "component_units")
    assert {"patient_ref", "required_antigens",
            "antibody_screen_negative"} <= columns_of(store, "order_lines")
