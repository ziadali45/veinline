"""Schema migrations 67 to 72 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONOR_REF,
    _NOTES,
    _UNIT_REF,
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
)
