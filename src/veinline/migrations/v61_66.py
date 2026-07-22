"""Schema migrations 61 to 66 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONOR_REF,
    _NOTES,
    _blank_texts,
    _flag,
    _flags,
    _index,
    _int,
    _ints,
    _migration,
    _optional_texts,
    _pk,
    _ref,
    _table,
    _text,
    _texts,
)

PART: tuple[tuple[int, str], ...] = (
    (
        61,
        _migration(
            # Blood shortage playbook: one assessment freezing a
            # stock cell's issuable units, exact daily use (fraction
            # text), and the raw/effective alert levels hysteresis
            # decided; cover and gaps derive live. Actions record
            # the prescribed response, hospital-facing kinds carrying
            # hospital/channel/acknowledged as the communication log.
            _table(
                "shortage_assessments",
                _pk("assessment_id"),
                _texts("site_name component_type blood_group"),
                _int("available_units"),
                _texts("daily_use previous_level raw_level level recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (available_units BETWEEN 0 AND 1000000)",
                "CHECK (raw_level IN ('green', 'amber', 'red'))",
                "CHECK (level IN ('green', 'amber', 'red'))",
                "CHECK (previous_level IN ('', 'green', 'amber', 'red'))",
            ),
            _index("shortage_assessments_cell_idx", "shortage_assessments",
                   "site_name, component_type, blood_group, recorded_at, assessment_id"),
            _table(
                "shortage_actions",
                _pk("action_id"),
                _ref("assessment_id", "shortage_assessments", "assessment_id"),
                _text("kind"),
                _int("units"),
                _blank_texts("hospital_name channel"),
                _flag("acknowledged"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (units BETWEEN 0 AND 1000000)",
                "CHECK (acknowledged IN (0, 1))",
            ),
            _index("shortage_actions_assessment_idx", "shortage_actions",
                   "assessment_id, recorded_at, action_id"),
        ),
    ),
    (
        62,
        _migration(
            # Targeted donor recall campaigns: one campaign freezing
            # its segment rule (group, antigen-negative set as JSON,
            # lapsed window), channel mix, target, capacity, budget,
            # and stop thresholds (response floor as exact fraction
            # text), plus one funnel outcome row per campaign day.
            # Conversion, cost, pacing, and stop verdicts are derived.
            _table(
                "recall_campaigns",
                _pk("campaign_id"),
                _texts("name blood_group required_antigens"),
                _ints("lapsed_min_days lapsed_max_days segment_size"
                      " target_usable_units daily_booking_capacity duration_days"
                      " budget_minor max_cost_per_usable_minor"
                      " sms_contacts email_contacts phone_contacts letter_contacts"
                      " sms_cost_minor email_cost_minor phone_cost_minor"
                      " letter_cost_minor"),
                _texts("min_response_rate recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (lapsed_min_days >= 1 AND lapsed_max_days >= lapsed_min_days)",
                "CHECK (segment_size >= 1 AND target_usable_units >= 1)",
                "CHECK (target_usable_units <= segment_size)",
                "CHECK (daily_booking_capacity >= 1 AND duration_days >= 1)",
                "CHECK (budget_minor >= 0 AND max_cost_per_usable_minor >= 1)",
                "CHECK (sms_contacts + email_contacts + phone_contacts"
                " + letter_contacts = segment_size)",
            ),
            _index("recall_campaigns_group_idx", "recall_campaigns",
                   "blood_group, recorded_at, campaign_id"),
            _table(
                "recall_campaign_outcomes",
                _pk("outcome_id"),
                _ref("campaign_id", "recall_campaigns", "campaign_id"),
                _ints("day_index contacted responses bookings donations"
                      " usable_units spend_minor"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (campaign_id, day_index)",
                "CHECK (day_index >= 1 AND spend_minor >= 0)",
                "CHECK (contacted >= responses AND responses >= bookings"
                " AND bookings >= donations AND donations >= usable_units"
                " AND usable_units >= 0)",
            ),
            _index("recall_outcomes_campaign_idx", "recall_campaign_outcomes",
                   "campaign_id, day_index, outcome_id"),
        ),
    ),
    (
        63,
        _migration(
            # Transfusion threshold decisions: frozen inputs only
            # (measurement exact as integer/Fraction text, units,
            # reassessment, override reason + justification); the
            # appropriateness verdict derives live from policy.
            _table(
                "threshold_decisions",
                _pk("decision_id"),
                _texts("patient_ref component_type context"),
                "hb_g_l INTEGER",
                "platelet_count INTEGER",
                _optional_texts("inr fibrinogen_g_l"),
                "weight_grams INTEGER",
                _int("units_given"),
                _flag("reassessed_between_units"),
                _text("override_reason"),
                _blank_texts("override_justification"),
                _texts("decided_at recorded_by"),
                _NOTES,
                "CHECK (units_given >= 0)",
                "CHECK (reassessed_between_units IN (0, 1))",
            ),
            _index("threshold_decisions_patient_idx", "threshold_decisions",
                   "patient_ref, decided_at, decision_id"),
            _index("threshold_decisions_component_idx", "threshold_decisions",
                   "component_type, decided_at, decision_id"),
        ),
    ),
    (
        64,
        _migration(
            # Donor session site evaluations: one row freezing the
            # venue measures, yield history, spend, and thresholds an
            # evaluation was judged under (minimum score as exact
            # fraction text). Scores, cost per donation, the
            # keep/relocate/drop recommendation, and trial verdict
            # are derived live, never stored.
            _table(
                "site_evaluations",
                _pk("evaluation_id"),
                _texts("site_id site_name kind"),
                _ints("access_minutes target_access_minutes space_sqm"
                      " required_space_sqm available_power_kw required_power_kw"),
                _flag("backup_power"),
                _ints("parking_spaces required_parking_spaces"
                      " catchment_population target_catchment_population"
                      " donation_stations sessions_held attendees donations"
                      " usable_units total_cost_minor sessions_per_year"
                      " target_donations_per_session"
                      " max_cost_per_donation_minor"),
                _texts("min_overall_score recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (kind IN ('established', 'trial'))",
                "CHECK (backup_power IN (0, 1))",
                "CHECK (sessions_held >= 1 AND sessions_per_year >= 1)",
                "CHECK (attendees >= donations AND donations >= usable_units"
                " AND usable_units >= 0)",
                "CHECK (total_cost_minor >= 0"
                " AND max_cost_per_donation_minor >= 1)",
                "CHECK (donation_stations >= 1 AND required_power_kw >= 1)",
            ),
            _index("site_evaluations_site_idx", "site_evaluations",
                   "site_id, recorded_at, evaluation_id"),
            _index("site_evaluations_kind_idx", "site_evaluations",
                   "kind, recorded_at, evaluation_id"),
        ),
    ),
    (
        65,
        _migration(
            # Donor consent: one row per grant of one scope on one
            # form version (expiry frozen as granted, status derived
            # live), and one row per withdrawal naming its grant.
            # Coverage, suspension, and re-consent triggers derive
            # from these rows and the form catalogue, never stored.
            _table(
                "consent_grants",
                _pk("grant_id"),
                _DONOR_REF,
                _text("scope"),
                _int("form_version"),
                _texts("method granted_on expires_on"),
                _ACTOR,
                _NOTES,
                "CHECK (scope IN ('donation', 'testing', 'research',"
                " 'contact_email', 'contact_sms', 'contact_phone',"
                " 'contact_post', 'data_sharing'))",
                "CHECK (method IN ('in_person', 'paper', 'online', 'phone'))",
                "CHECK (form_version >= 1 AND expires_on > granted_on)",
            ),
            _index("consent_grants_donor_idx", "consent_grants",
                   "donor_id, scope, granted_on, grant_id"),
            _table(
                "consent_withdrawals",
                _pk("withdrawal_id"),
                _ref("grant_id", "consent_grants", "grant_id"),
                _DONOR_REF,
                _texts("scope withdrawn_on reason"),
                _ACTOR,
                _NOTES,
                "UNIQUE (grant_id)",
                "CHECK (scope IN ('donation', 'testing', 'research',"
                " 'contact_email', 'contact_sms', 'contact_phone',"
                " 'contact_post', 'data_sharing'))",
            ),
            _index("consent_withdrawals_donor_idx", "consent_withdrawals",
                   "donor_id, withdrawn_on, withdrawal_id"),
        ),
    ),
    (
        66,
        _migration(
            # Remote blood fridge issue: each issue freezes the
            # fridge stock snapshot it was judged against (par counts,
            # exact temperature fractions as text, monitoring and
            # wastage counts), so par standing, excursion quarantine,
            # allocation, eligibility, and replenishment all derive
            # live from frozen inputs and are never stored.
            _table(
                "remote_fridge_stock",
                _pk("stock_id"),
                _texts("fridge_id site_name component_type"),
                _ints("o_neg_on_hand o_neg_par o_pos_on_hand o_pos_par"
                      " a_neg_on_hand a_neg_par a_pos_on_hand a_pos_par"
                      " expiring_within_48h units_received expired_wasted"
                      " temperature_wasted damaged_wasted"),
                _texts("current_temperature_celsius min_temperature_celsius"
                       " max_temperature_celsius"),
                _ints("minutes_out_of_band longest_excursion_minutes"
                      " readings_expected readings_recorded"),
                _flag("alarm_acknowledged"),
                _texts("expected_daily_use recorded_at recorded_by"),
                "CHECK (component_type IN ('red_cells', 'whole_blood'))",
                "CHECK (o_neg_par >= 1 AND o_pos_par >= 1"
                " AND a_neg_par >= 1 AND a_pos_par >= 1)",
                "CHECK (o_neg_on_hand >= 0 AND o_pos_on_hand >= 0"
                " AND a_neg_on_hand >= 0 AND a_pos_on_hand >= 0)",
                "CHECK (expired_wasted + temperature_wasted"
                " + damaged_wasted <= units_received)",
                "CHECK (readings_expected >= 1"
                " AND readings_recorded BETWEEN 0 AND readings_expected)",
                "CHECK (longest_excursion_minutes"
                " BETWEEN 0 AND minutes_out_of_band)",
                "CHECK (alarm_acknowledged IN (0, 1))",
            ),
            _index("remote_stock_fridge_idx", "remote_fridge_stock",
                   "fridge_id, recorded_at, stock_id"),
            _table(
                "remote_issues",
                _pk("issue_id"),
                _ref("stock_id", "remote_fridge_stock", "stock_id"),
                _texts("patient_ref patient_group"),
                _int("units_requested"),
                _flags("antibody_screen_negative patient_group_confirmed"
                       " historical_antibody"),
                _ints("sample_age_minutes shortest_unit_expiry_hours"),
                _flag("emergency_override"),
                _text("issued_at"),
                _ACTOR,
                _NOTES,
                "CHECK (units_requested BETWEEN 1 AND 20)",
                "CHECK (sample_age_minutes >= 0"
                " AND shortest_unit_expiry_hours >= 0)",
                "CHECK (antibody_screen_negative IN (0, 1)"
                " AND patient_group_confirmed IN (0, 1)"
                " AND historical_antibody IN (0, 1)"
                " AND emergency_override IN (0, 1))",
            ),
            _index("remote_issues_stock_idx", "remote_issues",
                   "stock_id, issued_at, issue_id"),
            _index("remote_issues_patient_idx", "remote_issues",
                   "patient_ref, issued_at, issue_id"),
        ),
    ),
)
