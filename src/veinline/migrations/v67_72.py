"""Schema migrations 67 to 72 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _DONOR_REF,
    _NOTES,
    _flags,
    _index,
    _int,
    _migration,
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
)
