"""Schema migrations 55 to 60 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONATION_REF,
    _DONOR_REF,
    _HOSPITAL_REF,
    _NOTES,
    _UNIT_REF,
    _blank_texts,
    _composite_pk,
    _flag,
    _flags,
    _index,
    _int,
    _ints,
    _migration,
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
        55,
        _migration(
            # Component QC sampling: one sampled unit with its verdict,
            # and its measurements each snapshotting the exact limits
            # and criterion they were judged against. Fractions are
            # text; a unit is sampled once, so unit_id is unique.
            _table(
                "component_qc_samples",
                _pk("sample_id"),
                _ref("unit_id", "component_units", "unit_id"),
                _texts("component_type sampled_at outcome reason_codes"),
                _ACTOR,
                _NOTES,
            ),
            "        CREATE UNIQUE INDEX component_qc_samples_unit_idx\n"
            "            ON component_qc_samples (unit_id);\n",
            _index("component_qc_samples_month_idx", "component_qc_samples",
                   "component_type, sampled_at, sample_id"),
            _table(
                "component_qc_measurements",
                _ref("sample_id", "component_qc_samples", "sample_id"),
                _texts("parameter value"),
                _flag("passed"),
                _optional_texts("lower_limit upper_limit"),
                _text("criterion"),
                _composite_pk("sample_id", "parameter"),
                "CHECK (passed IN (0, 1))",
            ),
        ),
    ),
    (
        56,
        _migration(
            # Advanced donor eligibility: one judged assessment per
            # row with its decision, earliest/reassess dates, exact
            # IRA score (fraction as text), and itemised findings.
            # The catalogue version judged under is frozen on the row.
            _table(
                "eligibility_adv_assessments",
                _pk("assessment_id"),
                _DONOR_REF,
                _texts("assessed_on decision"),
                _flags("eligible permanent"),
                _optional_texts("earliest_eligible_on reassess_on"),
                _ints("ira_score ira_max_score"),
                _texts("ira_band ira_fraction finding_codes catalogue_version"),
                _ACTOR,
                _NOTES,
                "CHECK (eligible IN (0, 1) AND permanent IN (0, 1))",
                "CHECK (ira_score BETWEEN 0 AND ira_max_score)",
                "CHECK (permanent = 0 OR earliest_eligible_on IS NULL)",
            ),
            _index("eligibility_adv_donor_idx", "eligibility_adv_assessments",
                   "donor_id, assessed_on, assessment_id"),
            _index("eligibility_adv_decision_idx", "eligibility_adv_assessments",
                   "decision, reassess_on, assessment_id"),
            _table(
                "eligibility_adv_findings",
                _ref("assessment_id", "eligibility_adv_assessments", "assessment_id"),
                _texts("code category kind"),
                _optional_texts("anchor_on eligible_on"),
                _text("detail"),
                _composite_pk("assessment_id", "code"),
            ),
            _index("eligibility_adv_finding_category_idx",
                   "eligibility_adv_findings", "category, code, assessment_id"),
        ),
    ),
    (
        57,
        _migration(
            # Hospital transfusion committee: sittings with their
            # standing agenda (JSON identifiers) and presented KPI
            # counts, and the actions a quorate sitting raises.
            _table(
                "committee_meetings",
                _pk("meeting_id"),
                _HOSPITAL_REF,
                _text("held_on"),
                "cadence_months INTEGER NOT NULL CHECK (cadence_months IN (1, 2, 3, 6))",
                _text("chair"),
                _ints("attendees quorum"),
                _text_default("agenda_items", "[]"),
                _texts("period_start period_end"),
                _ints("issued_units wasted_units crossmatched_units transfused_units"),
                _ints("transfusion_episodes single_unit_episodes"),
                _ACTOR,
                _NOTES,
                "CHECK (attendees >= 0 AND quorum >= 1)",
                "CHECK (period_start <= period_end AND period_end < held_on)",
                "CHECK (issued_units >= 0 AND wasted_units BETWEEN 0 AND issued_units)",
                "CHECK (crossmatched_units >= 0 AND transfused_units >= 0)",
                "CHECK (single_unit_episodes BETWEEN 0 AND transfusion_episodes)",
                "CHECK (transfusion_episodes <= transfused_units)",
            ),
            _index("committee_meetings_hospital_idx", "committee_meetings",
                   "hospital_id, held_on, meeting_id"),
            _table(
                "committee_actions",
                _pk("action_id"),
                _ref("meeting_id", "committee_meetings", "meeting_id"),
                _HOSPITAL_REF,
                _texts("title owner priority opened_on due_on status"),
                _optional_text("closed_on"),
                _blank_texts("closure_note"),
                _ACTOR,
                _NOTES,
                "CHECK (due_on >= opened_on)",
                "CHECK (status IN ('open', 'closed'))",
                "CHECK ((status = 'open' AND closed_on IS NULL)"
                " OR (status = 'closed' AND closed_on >= opened_on))",
            ),
            _index("committee_actions_hospital_idx", "committee_actions",
                   "hospital_id, status, due_on, action_id"),
            _index("committee_actions_meeting_idx", "committee_actions",
                   "meeting_id, due_on, action_id"),
        ),
    ),
    (
        58,
        _migration(
            # Typed donor panel: one membership row per enrolled
            # donor, freezing how extensively they were typed when
            # they joined; coverage itself is always derived live
            # from the current phenotype snapshot, never this row.
            _table(
                "donor_panel_members",
                _ref("donor_id", "donors", "donor_id"),
                _text("enrolled_on"),
                _ints("typed_count_at_enrolment negative_count_at_enrolment"),
                _ACTOR,
                _NOTES,
                _composite_pk("donor_id"),
                "CHECK (typed_count_at_enrolment BETWEEN 0 AND 16)",
                "CHECK (negative_count_at_enrolment"
                " BETWEEN 0 AND typed_count_at_enrolment)",
            ),
            _index("donor_panel_enrolled_idx", "donor_panel_members",
                   "enrolled_on, donor_id"),
        ),
    ),
    (
        59,
        _migration(
            # Plasma for fractionation: one pool of one class with its
            # exact volumes and inventory-hold end, its members (a unit
            # joins one pool ever, so unit_id is unique), one frozen
            # shipment per pool, product yields judged exactly
            # (fractions as text), and lookback cases implicating a
            # pool when a member donation later tests reactive.
            _table(
                "fractionation_pools",
                _pk("pool_id"),
                _texts("plasma_class status"),
                _ints("target_volume_ml total_volume_ml unit_count"),
                _texts("assembled_at hold_until"),
                _ACTOR,
                _NOTES,
                "CHECK (target_volume_ml > 0 AND total_volume_ml > 0)",
                "CHECK (unit_count > 0)",
            ),
            _index("fractionation_pools_status_idx", "fractionation_pools",
                   "status, hold_until, pool_id"),
            _table(
                "fractionation_pool_members",
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _UNIT_REF,
                _DONATION_REF,
                _DONOR_REF,
                _int("volume_ml"),
                _text("grade"),
                _composite_pk("pool_id", "unit_id"),
                "CHECK (volume_ml > 0)",
            ),
            "        CREATE UNIQUE INDEX fractionation_members_unit_idx\n"
            "            ON fractionation_pool_members (unit_id);\n",
            _index("fractionation_members_donation_idx",
                   "fractionation_pool_members", "donation_id, pool_id"),
            _table(
                "fractionation_shipments",
                _pk("shipment_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _texts("fractionator shipped_at"),
                _int("volume_ml"),
                _text("celsius"),
                _ACTOR,
                _NOTES,
                "CHECK (volume_ml > 0)",
            ),
            "        CREATE UNIQUE INDEX fractionation_shipments_pool_idx\n"
            "            ON fractionation_shipments (pool_id);\n",
            _table(
                "fractionation_yields",
                _pk("yield_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _texts("product expected actual recovery standing recorded_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (pool_id, product)",
            ),
            _table(
                "fractionation_lookback_cases",
                _pk("case_id"),
                _ref("pool_id", "fractionation_pools", "pool_id"),
                _DONATION_REF,
                _DONOR_REF,
                _text("pool_status"),
                _int("implicated_volume_ml"),
                _texts("exposure_fraction opened_at"),
                _ACTOR,
                _NOTES,
                "UNIQUE (pool_id, donation_id)",
                "CHECK (implicated_volume_ml > 0)",
            ),
            _index("fractionation_lookback_donation_idx",
                   "fractionation_lookback_cases", "donation_id, case_id"),
        ),
    ),
    (
        60,
        _migration(
            # Donor centre capacity planning: one plan freezing a
            # centre's sessions, stations, staff, demand, and exact
            # yield fraction (text), plus recorded scenario deltas
            # against it. Throughput and gaps are always derived
            # from these inputs, never stored.
            _table(
                "capacity_plans",
                _pk("plan_id"),
                _text("centre_name"),
                _ints("period_days sessions session_minutes chairs beds"
                      " chair_minutes bed_minutes turnaround_minutes"
                      " nurses screeners medical_officers nurse_minutes"
                      " screener_minutes medical_officer_minutes"
                      " demand_donations"),
                _texts("yield_fraction recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (period_days BETWEEN 1 AND 366)",
                "CHECK (sessions BETWEEN 1 AND 1464)",
                "CHECK (session_minutes BETWEEN 30 AND 960)",
                "CHECK (chairs BETWEEN 0 AND 200 AND beds BETWEEN 0 AND 200)",
                "CHECK (chairs + beds >= 1)",
                "CHECK (demand_donations >= 0)",
            ),
            _index("capacity_plans_centre_idx", "capacity_plans",
                   "centre_name, recorded_at, plan_id"),
            _table(
                "capacity_scenarios",
                _pk("scenario_id"),
                _ref("plan_id", "capacity_plans", "plan_id"),
                _ints("extra_sessions extended_minutes extra_chairs extra_beds"
                      " extra_nurses extra_screeners extra_medical_officers"),
                _text("recorded_at"),
                _ACTOR,
                _NOTES,
                "CHECK (extra_sessions >= 0 AND extended_minutes >= 0)",
                "CHECK (extra_chairs >= 0 AND extra_beds >= 0)",
                "CHECK (extra_nurses >= 0 AND extra_screeners >= 0"
                " AND extra_medical_officers >= 0)",
            ),
            _index("capacity_scenarios_plan_idx", "capacity_scenarios",
                   "plan_id, recorded_at, scenario_id"),
        ),
    ),
)
