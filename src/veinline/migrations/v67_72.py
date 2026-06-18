"""Schema migrations 67 to 72 (append-only; never edit)."""

from __future__ import annotations

from veinline.migrations.builders import (
    _ACTOR,
    _NOTES,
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
)
