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


def make_plan(**overrides: object) -> pbm.PbmPlan:
    values: dict[str, object] = {
        "plan_id": "PLAN-1", "screening_id": "SCR-1", "planned_on": date(2026, 11, 2),
        "iron_action": pbm.IronAction.ORAL, "iron_preparation": "ferrous_sulfate",
        "iron_dose_mg": 65, "iron_doses_per_week": 3, "iron_duration_days": 42,
        "txa_decision": pbm.TxaDecision.GIVE, "txa_dose_mg": 1000,
        "txa_contraindications": (), "salvage_planned": True, "planned_by": ACTOR,
    }
    values.update(overrides)
    return pbm.PbmPlan(**values)  # type: ignore[arg-type]


def make_salvage(**overrides: object) -> pbm.CellSalvageRecord:
    values: dict[str, object] = {
        "salvage_id": "SAL-1", "screening_id": "SCR-1", "collected_ml": 800,
        "processed_ml": 500, "returned_ml": 300, "recorded_on": date(2026, 12, 20),
        "recorded_by": ACTOR,
    }
    values.update(overrides)
    return pbm.CellSalvageRecord(**values)  # type: ignore[arg-type]


def make_episode(**overrides: object) -> pbm.TransfusionEpisode:
    values: dict[str, object] = {
        "episode_id": "EPI-1", "screening_id": "SCR-1", "transfused_on": date(2026, 12, 21),
        "pre_transfusion_hb_g_dl": Fraction(69, 10), "units_given": 1,
        "reassessed_between_units": False, "exception": pbm.TransfusionException.NONE,
        "recorded_by": ACTOR, "post_transfusion_hb_g_dl": Fraction(15, 2),
    }
    values.update(overrides)
    return pbm.TransfusionEpisode(**values)  # type: ignore[arg-type]
