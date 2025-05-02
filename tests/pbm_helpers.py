"""Factories for patient blood management tests."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from conftest import ACTOR
from veinline import pbm
from veinline.donors import Sex


def make_screening(**overrides: object) -> pbm.PreopScreening:
    values: dict[str, object] = {
        "screening_id": "SCR-1", "patient_ref": "PAT-1", "sex": Sex.FEMALE,
        "procedure": pbm.ProcedureCategory.MAJOR_ORTHOPAEDIC,
        "haemoglobin_g_dl": Fraction(23, 2), "screened_on": date(2026, 11, 1),
        "recorded_by": ACTOR, "ferritin_ng_ml": Fraction(20),
        "surgery_on": date(2026, 12, 20), "weight_grams": 70_000,
    }
    values.update(overrides)
    return pbm.PreopScreening(**values)  # type: ignore[arg-type]
