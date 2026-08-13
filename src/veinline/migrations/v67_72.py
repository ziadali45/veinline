"""Schema migrations 67 to 72 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONATION_REF,
    _DONOR_REF,
    _NOTES,
    _blank_texts,
    _composite_pk,
    _flag,
    _UNIT_REF,
    _blank_texts,
    _flags,
    _index,
    _int,
    _ints,
    _migration,
    _optional_texts,
    _optional_text,
    _pk,
    _ref,
    _table,
    _texts,
)

PART: tuple[tuple[int, str], ...] = (
    (
        67,
        _migration(
            # Autologous predeposit: one row per programme against a
            # scheduled operation and one per banked unit. Schedule
            # feasibility and reserve standing derive live from these
            # rows; a unit's status moves banked -> transfused /
            # discarded / expired and never into general inventory.
            _table(
                "autologous_programmes",
                _pk("programme_id"),
                _texts("patient_ref surgery_on enrolled_on status"),
                _int("units_requested"),
                _ACTOR,
                _NOTES,
                "CHECK (units_requested BETWEEN 1 AND 4)",
                "CHECK (status IN ('active', 'completed', 'cancelled'))",
                "CHECK (surgery_on > enrolled_on)",
            ),
            _index("autologous_programmes_patient_idx",
                   "autologous_programmes",
                   "patient_ref, surgery_on, programme_id"),
            _table(
                "autologous_units",
                _pk("unit_id"),
                _ref("programme_id", "autologous_programmes", "programme_id"),
                _texts("donated_on expires_on haemoglobin_g_l status"),
                _ACTOR,
                _NOTES,
                "CHECK (status IN ('banked', 'transfused', 'discarded',"
                " 'expired'))",
                "CHECK (expires_on > donated_on)",
            ),
            _index("autologous_units_programme_idx", "autologous_units",
                   "programme_id, donated_on, unit_id"),
        ),
    ),
    (
        68,
        _migration(
            # Directed donations: one row per patient request and one
            # per directed donation judged against it. Acceptance and
            # usability derive live from these rows; a confidential
            # exclusion is stored as a flag, never a reason anyone
            # outside the service can read back.
            _table(
                "directed_requests",
                _pk("request_id"),
                _texts("patient_ref patient_group component_type"
                       " needed_by requested_on status"),
                _int("units_requested"),
                _ACTOR,
                _NOTES,
                "CHECK (units_requested BETWEEN 1 AND 6)",
                "CHECK (status IN ('open', 'fulfilled', 'cancelled',"
                " 'expired'))",
                "CHECK (needed_by >= requested_on)",
            ),
            _index("directed_requests_patient_idx", "directed_requests",
                   "patient_ref, needed_by, request_id"),
            _table(
                "directed_donations",
                _pk("donation_id"),
                _ref("request_id", "directed_requests", "request_id"),
                _DONOR_REF,
                _texts("donor_group relationship donated_on"),
                _flags("confidential_exclusion irradiated"),
                _ACTOR,
                _NOTES,
                "CHECK (relationship IN ('parent', 'sibling', 'child',"
                " 'spouse', 'friend', 'community'))",
                "CHECK (confidential_exclusion IN (0, 1)"
                " AND irradiated IN (0, 1))",
            ),
            _index("directed_donations_request_idx", "directed_donations",
                   "request_id, donated_on, donation_id"),
        ),
    ),
    (
        69,
        _migration(
            # Bedside administration: one row per prescribed episode,
            # its two-person checks, its start/pause/resume/end
            # events, and its scheduled vitals. Duration, rate,
            # volume, and reaction verdicts derive live from these
            # rows; the episode row carries only current standing.
            _table(
                "administration_episodes",
                _pk("episode_id"),
                _texts("patient_ref unit_id component_type indication"
                       " planned_at status"),
                _ints("prescribed_volume_ml prescribed_rate_ml_hr"
                      " infused_volume_ml"),
                _flags("consent_confirmed"),
                _optional_texts("started_at ended_at"),
                _blank_texts("wastage_reason"),
                _ACTOR,
                _NOTES,
                "CHECK (component_type IN ('whole_blood', 'red_cells',"
                " 'plasma', 'platelets', 'cryoprecipitate'))",
                "CHECK (status IN ('planned', 'checking', 'running',"
                " 'interrupted', 'completed', 'abandoned'))",
                "CHECK (consent_confirmed = 1)",
                "CHECK (prescribed_volume_ml BETWEEN 5 AND 1500)",
                "CHECK (prescribed_rate_ml_hr BETWEEN 5 AND 1000)",
                "CHECK (infused_volume_ml BETWEEN 0 AND prescribed_volume_ml)",
                "CHECK (wastage_reason IN ('', 'reaction_suspected',"
                " 'patient_deterioration', 'unit_defect',"
                " 'max_duration_exceeded', 'clinical_decision',"
                " 'identity_mismatch'))",
            ),
            _index("administration_episodes_patient_idx",
                   "administration_episodes",
                   "patient_ref, planned_at, episode_id"),
            _table(
                "administration_checks",
                _pk("check_id"),
                _ref("episode_id", "administration_episodes", "episode_id"),
                _texts("checker_one checker_two checked_at"),
                _flags("unit_match patient_match"),
                _ACTOR,
                _NOTES,
                "CHECK (unit_match IN (0, 1) AND patient_match IN (0, 1))",
            ),
            _index("administration_checks_episode_idx",
                   "administration_checks",
                   "episode_id, checked_at, check_id"),
            _table(
                "administration_events",
                _pk("event_id"),
                _ref("episode_id", "administration_episodes", "episode_id"),
                _texts("kind occurred_at"),
                _int("infused_volume_ml"),
                _blank_texts("reason"),
                _ACTOR,
                _NOTES,
                "CHECK (kind IN ('started', 'interrupted', 'resumed',"
                " 'completed', 'abandoned'))",
                "CHECK (infused_volume_ml >= 0)",
            ),
            _index("administration_events_episode_idx",
                   "administration_events",
                   "episode_id, occurred_at, event_id"),
            _table(
                "administration_vitals",
                _pk("observation_id"),
                _ref("episode_id", "administration_episodes", "episode_id"),
                _texts("phase observed_at"),
                _ints("temperature_tenths_c pulse_bpm systolic_mmhg"
                      " diastolic_mmhg"),
                _ACTOR,
                _NOTES,
                "CHECK (phase IN ('baseline', 'fifteen_minute', 'hourly',"
                " 'completion'))",
                "CHECK (temperature_tenths_c BETWEEN 300 AND 450)",
                "CHECK (pulse_bpm BETWEEN 20 AND 250)",
                "CHECK (systolic_mmhg > diastolic_mmhg)",
            ),
            _index("administration_vitals_episode_idx",
                   "administration_vitals",
                   "episode_id, observed_at, observation_id"),
        ),
    ),
    (
        70,
        _migration(
            # Red-cell antibody investigation: one row per case opened
            # against a sample, one per panel cell with its antigen
            # doses as JSON lists, one conclusion per case, and the
            # permanent historical-antibody record that a later
            # negative screen never deletes (evanescence).
            _table(
                "antibody_cases",
                _pk("case_id"),
                _texts("patient_ref sample_id screen_result opened_on status"),
                _optional_text("closed_on"),
                _ACTOR,
                _NOTES,
                "CHECK (screen_result IN ('positive', 'negative',"
                " 'inconclusive'))",
                "CHECK (status IN ('open', 'investigating', 'concluded',"
                " 'inconclusive', 'closed', 'cancelled'))",
                "CHECK (closed_on IS NULL OR closed_on >= opened_on)",
            ),
            _index("antibody_cases_patient_idx", "antibody_cases",
                   "patient_ref, opened_on, case_id"),
            _table(
                "antibody_panel_cells",
                _ref("case_id", "antibody_cases", "case_id"),
                _texts("cell_id homozygous_antigens heterozygous_antigens"),
                _int("grade"),
                "enzyme_grade INTEGER",
                _ACTOR,
                _NOTES,
                _composite_pk("case_id", "cell_id"),
                "CHECK (grade BETWEEN 0 AND 4)",
                "CHECK (enzyme_grade IS NULL"
                " OR enzyme_grade BETWEEN 0 AND 4)",
            ),
            _table(
                "antibody_conclusions",
                _ref("case_id", "antibody_cases", "case_id"),
                _texts("specificities antigen_negative_required concluded_on"),
                _flag("clinically_significant"),
                _ACTOR,
                _NOTES,
                _composite_pk("case_id"),
                "CHECK (clinically_significant IN (0, 1))",
            ),
            _table(
                "antibody_history",
                _pk("history_id"),
                _texts("patient_ref specificity first_identified_on"),
                _blank_texts("source_case_id"),
                _flag("clinically_significant"),
                _ACTOR,
                _NOTES,
                "CHECK (clinically_significant IN (0, 1))",
            ),
            "        CREATE UNIQUE INDEX antibody_history_patient_idx\n"
            "            ON antibody_history (patient_ref, specificity);\n",
        ),
    ),
    (
        71,
        _migration(
            # Component modification orders: one row per prescribed
            # modification with its segregated lifecycle, and one
            # per paediatric aliquot child cut from the parent.
            # Expiry caps and residual arithmetic derive from the
            # stored snapshots, never from a later unit state.
            _table(
                "modification_orders",
                _pk("order_id"),
                _UNIT_REF,
                _texts("component_type modification_type requested_by"
                       " requested_at collected_at original_expires_at"
                       " status aliquot_volumes_ml"),
                _ints("parent_volume_ml dose_gy wash_cycles"
                      " target_volume_ml residual_leukocytes"),
                _flags("open_system"),
                _blank_texts("filter_lot decision_by decision_reason"
                             " started_by completed_by"),
                _optional_texts("decision_at started_at completed_at"
                                " modified_expires_at"),
                "residual_ml INTEGER",
                _ACTOR,
                _NOTES,
                "CHECK (status IN ('requested', 'approved', 'in_progress',"
                " 'completed', 'rejected', 'cancelled'))",
                "CHECK (modification_type IN ('irradiation', 'washing',"
                " 'volume_reduction', 'aliquoting',"
                " 'leukodepletion_pre_storage',"
                " 'leukodepletion_post_storage', 'pathogen_reduction'))",
                "CHECK (parent_volume_ml > 0 AND dose_gy >= 0"
                " AND wash_cycles >= 0 AND target_volume_ml >= 0"
                " AND residual_leukocytes >= 0 AND open_system IN (0, 1))",
                "CHECK (residual_ml IS NULL OR residual_ml >= 0)",
            ),
            _index("modification_orders_unit_idx", "modification_orders",
                   "unit_id, requested_at, order_id"),
            _index("modification_orders_status_idx", "modification_orders",
                   "status, requested_at, order_id"),
            _table(
                "modification_aliquots",
                _pk("aliquot_id"),
                _ref("order_id", "modification_orders", "order_id"),
                _ref("parent_unit_id", "component_units", "unit_id"),
                _ints("sequence volume_ml"),
                _texts("expires_at"),
                _ACTOR,
                _NOTES,
                "CHECK (sequence >= 1 AND volume_ml > 0)",
                "UNIQUE (order_id, sequence)",
            ),
            _index("modification_aliquots_order_idx",
                   "modification_aliquots", "order_id, sequence"),
            _index("modification_aliquots_parent_idx",
                   "modification_aliquots", "parent_unit_id, aliquot_id"),
        ),
    ),
    (
        72,
        _migration(
            # Post-donation information: one row per donor-initiated
            # report, one per component disposition the report
            # triggered, and one per donor notification dispatched.
            # The report detail is the donor's own account; component
            # actions name a hospital for recall notices but never a
            # recipient, and notifications never carry patient data.
            _table(
                "pdi_reports",
                _pk("report_id"),
                _DONOR_REF,
                _DONATION_REF,
                _texts("donated_on reported_at onset_on category details"
                       " channel status"),
                _optional_texts("triaged_at actioned_at closed_at"),
                _ACTOR,
                _NOTES,
                "CHECK (category IN ('illness', 'medication_started',"
                " 'risk_behaviour', 'travel', 'vaccination',"
                " 'positive_test_elsewhere', 'other'))",
                "CHECK (channel IN ('phone', 'email', 'in_person',"
                " 'web_form', 'letter', 'clinician'))",
                "CHECK (status IN ('received', 'triaged', 'actioned',"
                " 'closed'))",
                "CHECK (onset_on <= substr(reported_at, 1, 10))",
                "CHECK (donated_on <= substr(reported_at, 1, 10))",
            ),
            _index("pdi_reports_status_idx", "pdi_reports",
                   "status, reported_at, report_id"),
            _index("pdi_reports_donation_idx", "pdi_reports",
                   "donation_id, reported_at, report_id"),
            _table(
                "pdi_component_actions",
                _pk("action_id"),
                _ref("report_id", "pdi_reports", "report_id"),
                _ref("unit_id", "component_units", "unit_id"),
                _texts("component_state disposition reason hospital_id"),
                _ACTOR,
                _NOTES,
                "CHECK (component_state IN ('in_stock', 'issued',"
                " 'transfused', 'expired', 'discarded'))",
                "CHECK (disposition IN ('quarantine',"
                " 'hospital_recall_notice',"
                " 'recipient_lookback_referral', 'no_action'))",
                "UNIQUE (report_id, unit_id)",
            ),
            _index("pdi_actions_report_idx", "pdi_component_actions",
                   "report_id, unit_id"),
            _table(
                "pdi_notifications",
                _pk("notification_id"),
                _ref("report_id", "pdi_reports", "report_id"),
                _DONOR_REF,
                _texts("template channel dispatched_on"),
                _ACTOR,
                _NOTES,
                "CHECK (template IN ('deferral',"
                " 'test_result_referral', 'thank_you_no_action'))",
                "CHECK (channel IN ('letter', 'email', 'phone',"
                " 'text', 'in_person'))",
            ),
            _index("pdi_notifications_report_idx", "pdi_notifications",
                   "report_id, dispatched_on, notification_id"),
        ),
    ),
)
