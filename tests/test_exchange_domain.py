"""Exact red-cell exchange arithmetic: Nadler, FCR, HbS projection."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import refused
from veinline import exchange as ex
from veinline.blood import BloodGroup
from veinline.donors import Sex


def test_nadler_male_exact() -> None:
    # 0.3669*1.75^3 + 0.03219*70 + 0.6041 = 4.8237546875 litres.
    assert ex.nadler_blood_volume_ml(Sex.MALE, 175, 70_000) == Fraction(3_087_203, 640)


def test_nadler_female_exact() -> None:
    # 0.3561*1.65^3 + 0.03308*60 + 0.1833 litres, in millilitres.
    assert ex.nadler_blood_volume_ml(Sex.FEMALE, 165, 60_000) == Fraction(301_419_657, 80_000)


def test_nadler_refuses_unspecified_sex_and_out_of_range_body() -> None:
    refused("nadler_sex_required",
            lambda: ex.nadler_blood_volume_ml(Sex.UNSPECIFIED, 175, 70_000))
    refused("height_cm_out_of_range", lambda: ex.nadler_blood_volume_ml(Sex.MALE, 119, 70_000))
    refused("weight_grams_out_of_range",
            lambda: ex.nadler_blood_volume_ml(Sex.MALE, 175, 29_999))


def test_fraction_remaining_exact_and_projection_inverts_it() -> None:
    remaining = ex.fraction_remaining(Fraction(85, 100), Fraction(30, 100),
                                      Fraction(25, 100), Fraction(30, 100))
    # (30/85) * (30/25) = 36/85: raising haematocrit dilutes HbS.
    assert remaining == Fraction(36, 85)
    projected = ex.projected_hbs(Fraction(85, 100), remaining,
                                 Fraction(25, 100), Fraction(30, 100))
    assert projected == Fraction(3, 10)


def test_fraction_remaining_at_same_haematocrit_is_hbs_ratio() -> None:
    remaining = ex.fraction_remaining(Fraction(9, 10), Fraction(3, 10),
                                      Fraction(27, 100), Fraction(27, 100))
    assert remaining == Fraction(1, 3)


def test_fraction_remaining_refuses_targets_needing_no_exchange() -> None:
    refused("fraction_remaining_not_below_one",
            lambda: ex.fraction_remaining(Fraction(40, 100), Fraction(39, 100),
                                          Fraction(25, 100), Fraction(30, 100)))


def test_parsers_are_exact() -> None:
    assert ex.parse_hbs_percent("82.5", "initial_hbs") == Fraction(33, 40)
    assert ex.parse_haematocrit("0.27", "initial_haematocrit") == Fraction(27, 100)
    assert ex.parse_exchange_weight_kg("70.5") == 70_500
    assert ex.parse_antibody_antigens("K,C") == ("C", "K")
    assert ex.parse_antibody_antigens(None) == ()
    refused("bad_initial_hbs", lambda: ex.parse_hbs_percent("high", "initial_hbs"))
    refused("initial_hbs_out_of_range", lambda: ex.parse_hbs_percent("101", "initial_hbs"))
    refused("unknown_antigen", lambda: ex.parse_antibody_antigens("Zz"))


def test_match_levels_name_their_antigens() -> None:
    assert ex.MatchLevel.RH_KELL.antigens == ("C", "c", "E", "e", "K")
    assert ex.MatchLevel.EXTENDED.antigens[-4:] == ("Jka", "Jkb", "S", "s")
    assert len(ex.MatchLevel.EXTENDED.antigens) == 11


def make_plan(**overrides: object) -> ex.ExchangePlan:
    values: dict[str, object] = {
        "plan_id": "RCE-1", "patient_ref": "SCD-1",
        "indication": ex.ExchangeIndication.ACUTE_CHEST, "sex": Sex.MALE,
        "height_cm": 175, "weight_grams": 70_000, "blood_group": BloodGroup.O_POS,
        "initial_haematocrit": Fraction(1, 4), "target_haematocrit": Fraction(3, 10),
        "initial_hbs": Fraction(17, 20), "target_hbs": Fraction(3, 10),
        "planned_on": date(2026, 12, 28),
        "created_at": datetime(2026, 12, 25, 9, 30, tzinfo=timezone.utc),
        "created_by": "nurse-1",
    }
    values.update(overrides)
    return ex.build_plan(**values)  # type: ignore[arg-type]


def test_plan_exact_volumes_units_and_iron() -> None:
    plan = make_plan(antibody_antigens=("K",))
    assert plan.total_blood_volume_ml == Fraction(3_087_203, 640)
    assert plan.fraction_remaining == Fraction(36, 85)
    assert plan.donor_rbc_ml == Fraction(101_877_699, 108_800)
    assert plan.units_required == 6  # 936.38ml / 168ml per unit, rounded up
    assert plan.supplied_rbc_ml == 1008 and plan.surplus_rbc_ml == Fraction(7_792_701, 108_800)
    assert plan.projected_hbs == Fraction(3, 10)
    assert plan.net_iron_mg == plan.donor_rbc_ml * Fraction(59, 50) - plan.iron_removed_mg
    assert plan.requirement.sickle_negative and plan.requirement.leucodepleted
    assert plan.requirement.antibody_negative_antigens == ("K",)
    assert plan.requirement.phenotype_match_antigens == ("C", "c", "E", "e", "K")


def test_haematocrit_neutral_exchange_is_iron_neutral() -> None:
    plan = make_plan(target_haematocrit=Fraction(1, 4))
    assert plan.net_iron_mg == 0
    assert plan.iron_infused_mg == plan.iron_removed_mg > 0


def test_plan_refusals() -> None:
    refused("target_haematocrit_too_high",
            lambda: make_plan(target_haematocrit=Fraction(34, 100)))
    refused("target_hbs_not_below_initial",
            lambda: make_plan(initial_hbs=Fraction(2, 5), target_hbs=Fraction(1, 2)))
    refused("haematocrit_rise_too_large",
            lambda: make_plan(initial_haematocrit=Fraction(1, 5),
                              target_haematocrit=Fraction(33, 100)))
    refused("plan_arithmetic_mismatch",
            lambda: ex.validate_plan(replace(make_plan(), units_required=5)))
    refused("sickle_negative_required",
            lambda: ex.validate_plan(replace(make_plan(), sickle_negative=False)))
