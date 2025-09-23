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
    assert ex.parse_antigen_list("K,C") == ("C", "K")
    assert ex.parse_antigen_list(None) == ()
    refused("bad_initial_hbs", lambda: ex.parse_hbs_percent("high", "initial_hbs"))
    refused("initial_hbs_out_of_range", lambda: ex.parse_hbs_percent("101", "initial_hbs"))
    refused("unknown_antigen", lambda: ex.parse_antigen_list("Zz"))


def test_match_levels_name_their_antigens() -> None:
    assert ex.MatchLevel.RH_KELL.antigens == ("C", "c", "E", "e", "K")
    assert ex.MatchLevel.EXTENDED.antigens[-4:] == ("Jka", "Jkb", "S", "s")
    assert len(ex.MatchLevel.EXTENDED.antigens) == 11


def _merged(defaults: dict[str, object], overrides: dict[str, object]) -> dict[str, object]:
    return {**defaults, **overrides}


def make_plan(**overrides: object) -> ex.ExchangePlan:
    return ex.build_plan(**_merged({  # type: ignore[arg-type]
        "plan_id": "RCE-1", "patient_ref": "SCD-1",
        "indication": ex.ExchangeIndication.ACUTE_CHEST, "sex": Sex.MALE,
        "height_cm": 175, "weight_grams": 70_000, "blood_group": BloodGroup.O_POS,
        "initial_haematocrit": Fraction(1, 4), "target_haematocrit": Fraction(3, 10),
        "initial_hbs": Fraction(17, 20), "target_hbs": Fraction(3, 10),
        "planned_on": date(2026, 12, 28),
        "created_at": datetime(2026, 12, 25, 9, 30, tzinfo=timezone.utc),
        "created_by": "nurse-1",
    }, overrides))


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


def make_session(**overrides: object) -> ex.ExchangeSession:
    return ex.validate_session(ex.ExchangeSession(**_merged({  # type: ignore[arg-type]
        "session_id": "EXS-1", "plan_id": "RCE-1", "patient_ref": "SCD-1",
        "machine_id": "APH-1",
        "performed_at": datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc),
        "units_used": 6, "processed_ml": 4200,
        "post_haematocrit": Fraction(29, 100), "post_hbs": Fraction(28, 100),
        "outcome": ex.ExchangeOutcome.COMPLETED, "recorded_by": "nurse-1",
    }, overrides)))


def test_session_assessment_met_and_missed() -> None:
    exchange_plan = make_plan()
    assert ex.assess_session(exchange_plan, make_session()).target_met
    missed = ex.assess_session(exchange_plan, make_session(post_hbs=Fraction(35, 100),
                                                  post_haematocrit=Fraction(34, 100)))
    assert not missed.target_met and missed.hbs_met is False
    assert missed.reason_codes == ("post_hbs_above_target",
                                   "post_haematocrit_above_target_band")
    pending = ex.assess_session(exchange_plan, make_session(post_hbs=None, post_haematocrit=None))
    assert pending.hbs_met is None and pending.haematocrit_met is None
    assert pending.reason_codes == ("post_hbs_missing", "post_haematocrit_missing")


def test_session_validation_and_stopped_assessment() -> None:
    refused("outcome_notes_required",
            lambda: make_session(outcome=ex.ExchangeOutcome.STOPPED))
    refused("units_used_required", lambda: make_session(units_used=0))
    stopped = make_session(outcome=ex.ExchangeOutcome.STOPPED, notes="access lost")
    assert ex.assess_session(make_plan(), stopped).reason_codes[0] == "session_stopped"


def test_summary_aggregates_iron_and_attainment() -> None:
    plan = make_plan()
    summary = ex.summarise("SCD-1", (plan,), (make_session(),))
    assert (summary.plans, summary.sessions, summary.units_used) == (1, 1, 6)
    assert summary.donor_rbc_supplied_ml == 1008
    assert summary.gross_iron_infused_mg == Fraction(1008 * 59, 50)
    assert summary.planned_net_iron_mg == plan.net_iron_mg
    assert summary.target_met_sessions == 1 and summary.latest_target_met is True
    assert summary.latest_post_hbs == Fraction(7, 25) and summary.reason_codes == ()
    empty = ex.summarise("SCD-1", (plan,), ())
    assert empty.latest_target_met is None
    assert empty.reason_codes == ("no_completed_session",)


def make_candidate(**overrides: object) -> ex.CandidateUnit:
    return ex.CandidateUnit(**_merged({  # type: ignore[arg-type]
        "unit_id": "U-1", "blood_group": BloodGroup.O_NEG, "sickle_negative": True,
        "leucodepleted": True, "negative_antigens": ("C", "c", "E", "e", "K"),
        "age_days": 6, "volume_ml": 280, "haematocrit": Fraction(3, 5),
    }, overrides))


def test_candidate_unit_suitable_exact_rbc() -> None:
    verdict = ex.check_candidate_unit(make_plan(), make_candidate())
    assert verdict.suitable and verdict.reason_codes == ()
    assert verdict.rbc_ml == 168
    assert verdict.required_negative_antigens == ("C", "c", "E", "e", "K")


def test_candidate_unit_reasons_accumulate() -> None:
    verdict = ex.check_candidate_unit(
        make_plan(antibody_antigens=("Fya",)),
        make_candidate(blood_group=BloodGroup.A_POS, sickle_negative=False,
                       leucodepleted=False, negative_antigens=("C", "K"), age_days=20))
    assert not verdict.suitable
    assert verdict.reason_codes == ("blood_group_incompatible", "not_sickle_negative",
                                    "not_leucodepleted", "phenotype_not_matched",
                                    "unit_too_old")
    assert verdict.missing_antigens == ("c", "E", "e", "Fya")


def test_candidate_matching_only_antigens_patient_lacks() -> None:
    # Patient is C-positive and e-positive: those need not be negative
    # on the unit, but c, E, and K still must be.
    verdict = ex.check_candidate_unit(
        make_plan(), make_candidate(negative_antigens=("c", "E", "K")),
        patient_negative_antigens=("c", "E", "K"))
    assert verdict.suitable
    assert verdict.required_negative_antigens == ("c", "E", "K")
