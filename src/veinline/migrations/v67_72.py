"""Schema migrations 67 to 72 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONATION_REF,
    _DONOR_REF,
    _NOTES,
    _flags,
    _index,
    _int,
    _migration,
    _optional_texts,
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
