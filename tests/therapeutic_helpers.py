"""Factories for therapeutic apheresis tests, on the conftest clock."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

from conftest import ACTOR, NOW
from veinline.therapeutic import DiagnosisCategory, TherapeuticPatient

# 70 kg at haematocrit 0.40: blood 4900 ml, plasma 2940, red cells 1960.
PATIENT = TherapeuticPatient("TP-1", DiagnosisCategory.NEUROLOGICAL, 70_000, Fraction(2, 5),
                             NOW, ACTOR)


def make_patient(patient_ref: str = "TP-1", **changes: object) -> TherapeuticPatient:
    return replace(PATIENT, patient_ref=patient_ref, **changes)  # type: ignore[arg-type]
