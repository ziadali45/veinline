"""PBM bundle: tranexamic acid, salvage, episode policy, scoring."""

from datetime import date
from fractions import Fraction

from conftest import TODAY, refused
from pbm_helpers import make_episode, make_plan, make_salvage, make_screening
from veinline import pbm
from veinline.pbm_bundle import evaluate_bundle

SCREENING = make_screening()


def test_txa_eligibility_and_dose_exact() -> None:
    minor = pbm.assess_txa(make_screening(procedure=pbm.ProcedureCategory.MINOR))
    assert minor.decision is pbm.TxaDecision.NOT_INDICATED and minor.dose_mg == 0
    eligible = pbm.assess_txa(SCREENING)  # 70 kg x 15 mg/kg capped at 1000
    assert eligible.eligible and eligible.dose_mg == 1000
    assert pbm.assess_txa(make_screening(weight_grams=50_000)).dose_mg == 750
    assert pbm.assess_txa(make_screening(weight_grams=63_000)).dose_mg == 900
    renal = pbm.assess_txa(SCREENING, ("severe_renal_impairment",))
    assert renal.eligible and renal.dose_mg == 500  # halved for renal clearance
    assert renal.reason_codes == ("caution:severe_renal_impairment",)
    history = pbm.assess_txa(SCREENING, ("thromboembolism_history",))
    assert history.eligible and history.dose_mg == 1000
    refused("unknown_txa_contraindication",
            lambda: pbm.assess_txa(SCREENING, ("bad_luck",)))


def test_txa_absolute_contraindications_withhold() -> None:
    assessment = pbm.assess_txa(SCREENING, ("seizure_history", "txa_allergy",
                                            "severe_renal_impairment"))
    assert not assessment.eligible
    assert assessment.decision is pbm.TxaDecision.WITHHOLD and assessment.dose_mg == 0
    assert assessment.absolute_contraindications == ("seizure_history", "txa_allergy")
    assert assessment.cautions == ("severe_renal_impairment",)
    assert assessment.reason_codes == ("contraindicated:seizure_history",
                                       "contraindicated:txa_allergy")


def test_validate_plan_coherence() -> None:
    stored = pbm.validate_plan(make_plan(
        txa_contraindications=("severe_renal_impairment", "thromboembolism_history")),
        SCREENING, today=TODAY)
    assert stored.txa_contraindications == ("severe_renal_impairment",
                                            "thromboembolism_history")
    refused("txa_contraindicated", lambda: pbm.validate_plan(
        make_plan(txa_contraindications=("txa_allergy",)), SCREENING, today=TODAY))
    minor = make_screening(procedure=pbm.ProcedureCategory.MINOR)
    refused("txa_not_indicated", lambda: pbm.validate_plan(make_plan(), minor, today=TODAY))
    refused("txa_indicated_not_given", lambda: pbm.validate_plan(
        make_plan(txa_decision=pbm.TxaDecision.NOT_INDICATED, txa_dose_mg=0),
        SCREENING, today=TODAY))
    refused("withhold_without_reason", lambda: pbm.validate_plan(
        make_plan(txa_decision=pbm.TxaDecision.WITHHOLD, txa_dose_mg=0),
        SCREENING, today=TODAY))
    noted = pbm.validate_plan(make_plan(txa_decision=pbm.TxaDecision.WITHHOLD, txa_dose_mg=0,
                                        notes="surgeon declined"), SCREENING, today=TODAY)
    assert noted.txa_decision is pbm.TxaDecision.WITHHOLD
    refused("iv_iron_doses_per_week", lambda: pbm.validate_plan(
        make_plan(iron_action=pbm.IronAction.INTRAVENOUS, iron_dose_mg=1000,
                  iron_duration_days=1), SCREENING, today=TODAY))
    refused("dose_without_iron", lambda: pbm.validate_plan(
        make_plan(iron_action=pbm.IronAction.NONE), SCREENING, today=TODAY))
    refused("plan_before_screening", lambda: pbm.validate_plan(
        make_plan(planned_on=date(2026, 10, 31)), SCREENING, today=TODAY))


def test_salvage_volumes_exact() -> None:
    record = pbm.validate_salvage(make_salvage(), SCREENING, today=TODAY)
    assert record.yield_fraction == Fraction(3, 8)
    assert record.equivalent_units == Fraction(6, 5)
    assert make_salvage(collected_ml=0, processed_ml=0, returned_ml=0).yield_fraction == 0
    refused("salvage_volume_order", lambda: pbm.validate_salvage(
        make_salvage(returned_ml=600), SCREENING, today=TODAY))
    refused("collected_ml_out_of_range", lambda: pbm.validate_salvage(
        make_salvage(collected_ml=10_001), SCREENING, today=TODAY))


def test_episode_threshold_boundaries() -> None:
    major = pbm.ProcedureCategory.MAJOR_ORTHOPAEDIC
    assert pbm.evaluate_episode(make_episode(), major).compliant  # 6.9 < 7, one unit
    at_line = pbm.evaluate_episode(
        make_episode(pre_transfusion_hb_g_dl=Fraction(7)), major)
    assert at_line.threshold_g_dl == 7 and not at_line.threshold_compliant
    cardiac = pbm.evaluate_episode(
        make_episode(pre_transfusion_hb_g_dl=Fraction(79, 10)),
        pbm.ProcedureCategory.CARDIAC)
    assert cardiac.threshold_g_dl == 8 and cardiac.threshold_compliant
    symptomatic = pbm.evaluate_episode(make_episode(
        pre_transfusion_hb_g_dl=Fraction(15, 2),
        exception=pbm.TransfusionException.SYMPTOMATIC_ANAEMIA), major)
    assert symptomatic.threshold_g_dl == 8 and symptomatic.threshold_compliant


def test_episode_single_unit_policy() -> None:
    major = pbm.ProcedureCategory.MAJOR_ORTHOPAEDIC
    reassessed = pbm.evaluate_episode(
        make_episode(units_given=2, reassessed_between_units=True), major)
    assert reassessed.compliant
    assert reassessed.reason_codes[-1] == "reassessed_between_units"
    rushed = pbm.evaluate_episode(make_episode(units_given=2), major)
    assert rushed.threshold_compliant and not rushed.single_unit_compliant
    assert not rushed.compliant
    bleeding = pbm.evaluate_episode(make_episode(
        pre_transfusion_hb_g_dl=Fraction(9), units_given=3,
        exception=pbm.TransfusionException.ACTIVE_BLEEDING), major)
    assert bleeding.compliant
    assert bleeding.reason_codes == ("exception:active_bleeding",
                                     "multiple_units_under_exception")
    refused("units_given_out_of_range", lambda: pbm.validate_episode(
        make_episode(units_given=0), SCREENING, today=TODAY))
    refused("episode_before_screening", lambda: pbm.validate_episode(
        make_episode(transfused_on=date(2026, 10, 31)), SCREENING, today=TODAY))


def test_bundle_full_and_empty_scores_exact() -> None:
    full = evaluate_bundle(SCREENING, make_plan(), (make_salvage(),), (make_episode(),))
    assert full.score == 1 and full.compliant
    assert (full.satisfied_count, full.applicable_count) == (6, 6) and full.missed == ()
    empty = evaluate_bundle(SCREENING, None, (), ())
    assert empty.score == Fraction(1, 4) and not empty.compliant
    assert empty.missed == ("iron_therapy", "tranexamic_acid", "cell_salvage")


def test_bundle_applicability_and_breaches() -> None:
    minor = make_screening(procedure=pbm.ProcedureCategory.MINOR,
                           haemoglobin_g_dl=Fraction(14), ferritin_ng_ml=Fraction(80))
    assert evaluate_bundle(minor, None, (), ()).score == 1  # only screening applies
    withheld = make_plan(txa_decision=pbm.TxaDecision.WITHHOLD, txa_dose_mg=0,
                         txa_contraindications=("txa_allergy",))
    bundle = evaluate_bundle(SCREENING, withheld, (make_salvage(),), ())
    assert bundle.applicable_count == 3 and bundle.score == 1  # TXA excluded, not failed
    late = make_screening(screened_on=date(2026, 12, 7))  # 13 days before surgery
    assert "screening_timely" in evaluate_bundle(late, make_plan(), (), ()).missed
    timely = make_screening(screened_on=date(2026, 12, 6))  # exactly 14 days
    assert "screening_timely" not in evaluate_bundle(timely, make_plan(), (), ()).missed
    breached = evaluate_bundle(SCREENING, make_plan(), (make_salvage(),),
                                   (make_episode(pre_transfusion_hb_g_dl=Fraction(9),
                                                 units_given=2),))
    assert breached.score == Fraction(2, 3)
    assert breached.missed == ("restrictive_threshold", "single_unit")


def test_txa_unweighed_patient_gets_capped_dose() -> None:
    unweighed = pbm.assess_txa(make_screening(weight_grams=None))
    assert unweighed.eligible and unweighed.dose_mg == 1000
    renal = pbm.assess_txa(make_screening(weight_grams=None),
                           ("severe_renal_impairment",))
    assert renal.dose_mg == 500 and renal.cautions == ("severe_renal_impairment",)


def test_plan_and_record_future_dates_refused() -> None:
    refused("dose_without_txa", lambda: pbm.validate_plan(
        make_plan(txa_decision=pbm.TxaDecision.WITHHOLD, txa_dose_mg=500,
                  notes="declined"), SCREENING, today=TODAY))
    refused("future_planned_on", lambda: pbm.validate_plan(
        make_plan(planned_on=date(2026, 12, 25)), SCREENING, today=TODAY))
    refused("future_recorded_on", lambda: pbm.validate_salvage(
        make_salvage(recorded_on=date(2026, 12, 25)), SCREENING, today=TODAY))
    refused("salvage_before_screening", lambda: pbm.validate_salvage(
        make_salvage(recorded_on=date(2026, 10, 31)), SCREENING, today=TODAY))
    refused("future_transfused_on", lambda: pbm.validate_episode(
        make_episode(transfused_on=date(2026, 12, 25)), SCREENING, today=TODAY))


def test_bundle_without_surgery_date_credits_screening() -> None:
    unscheduled = make_screening(surgery_on=None)
    bundle = evaluate_bundle(unscheduled, make_plan(), (make_salvage(),),
                                 (make_episode(),))
    screening = next(e for e in bundle.elements if e.name == "screening_timely")
    assert screening.applicable and screening.satisfied
    assert screening.reason_code == "surgery_date_not_set"
    assert bundle.score == 1 and bundle.missed == ()
