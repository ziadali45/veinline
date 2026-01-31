"""Advanced eligibility domain: exact windows and scoring."""

from datetime import date

import pytest

from conftest import refused
from veinline import eligibility_adv as adv

ON = date(2026, 12, 24)

def test_medication_catalogue_exact_windows() -> None:
    assert len(adv.MEDICATIONS) == 20
    windows = {med.code: med.washout_days for med in adv.MEDICATIONS}
    assert windows["isotretinoin"] == 30 and windows["dutasteride"] == 180
    assert windows["acitretin"] == 1095 and windows["etretinate"] is None
    assert windows["apixaban"] == 3 and windows["clopidogrel"] == 14
    assert adv.medication_by_code("Warfarin").washout_days == 7
    assert [med.code for med in adv.medications_in_category("antiplatelet")] == [
        "clopidogrel", "prasugrel", "ticagrelor", "aspirin", "ibuprofen"]
    refused("unknown_medication", lambda: adv.medication_by_code("caffeine"))
    refused("unknown_medication_category",
            lambda: adv.medications_in_category("vitamin"))


def test_medication_findings_boundaries() -> None:
    use = adv.MedicationUseAdv("isotretinoin", date(2026, 11, 25))
    finding = adv.medication_findings((use,), on=ON)[0]
    assert finding.code == "medication_isotretinoin"
    assert finding.kind is adv.FindingKind.TEMPORARY
    assert finding.eligible_on == date(2026, 12, 25)
    # On the eligible date itself the window has cleared.
    assert adv.medication_findings((use,), on=date(2026, 12, 25)) == ()
    still = adv.medication_findings(
        (adv.MedicationUseAdv("dutasteride", still_taking=True),), on=ON)[0]
    assert still.kind is adv.FindingKind.OPEN_ENDED and still.eligible_on is None
    permanent = adv.medication_findings(
        (adv.MedicationUseAdv("etretinate", date(2000, 1, 1)),), on=ON)[0]
    assert permanent.kind is adv.FindingKind.PERMANENT
    # Platelet-only drugs bar platelets, not whole blood.
    aspirin = adv.MedicationUseAdv("aspirin", date(2026, 12, 23))
    assert adv.medication_findings((aspirin,), on=ON) == ()
    platelet = adv.medication_findings((aspirin,), on=ON, for_platelets=True)[0]
    assert platelet.eligible_on == date(2026, 12, 26)


@pytest.mark.parametrize("use,code", [
    (adv.MedicationUseAdv("warfarin", ON, still_taking=True), "ambiguous_medication"),
    (adv.MedicationUseAdv("warfarin"), "incomplete_medication"),
    (adv.MedicationUseAdv("warfarin", date(2026, 12, 25)),
     "eligibility_date_in_future"),
])
def test_medication_answer_refusals(use: adv.MedicationUseAdv, code: str) -> None:
    refused(code, lambda: adv.medication_findings((use,), on=ON))


@pytest.mark.parametrize("region,nights,days", [
    ("west_africa", 6, 90), ("west_africa", 27, 90), ("west_africa", 28, 180),
    ("west_africa", 182, 180), ("west_africa", 183, 1095),
    ("south_asia", 14, 30), ("south_asia", 90, 90), ("south_asia", 200, 365),
    ("middle_east_rural", 27, 0), ("middle_east_rural", 28, 30),
    ("middle_east_rural", 183, 90), ("europe", 365, 0),
])
def test_travel_matrix_exact(region: str, nights: int, days: int) -> None:
    assert adv.travel_deferral_days(adv.travel_region_by_code(region), nights) == days


def test_travel_fever_and_prophylaxis_exact() -> None:
    region = adv.travel_region_by_code("southeast_asia")
    assert adv.travel_deferral_days(region, 14, fever_after_return=True) == 365
    assert adv.travel_deferral_days(region, 14, prophylaxis_completed=False) == 58
    assert adv.travel_deferral_days(
        region, 200, fever_after_return=True, prophylaxis_completed=False) == 393
    refused("travel_flags_without_risk", lambda: adv.travel_deferral_days(
        adv.travel_region_by_code("europe"), 7, fever_after_return=True))
    refused("implausible_travel_nights",
            lambda: adv.travel_deferral_days(region, 0))
    refused("unknown_travel_region", lambda: adv.travel_region_by_code("atlantis"))


def test_travel_findings_latest_return_and_boundary() -> None:
    trips = (adv.TravelInput("west_africa", date(2026, 9, 1), 14),
             adv.TravelInput("west_africa", date(2026, 10, 1), 14),
             adv.TravelInput("europe", date(2026, 12, 20), 7))
    finding = adv.travel_findings(trips, on=ON)[0]
    assert finding.code == "malaria_travel_west_africa"
    assert finding.anchor_on == date(2026, 10, 1)
    assert finding.eligible_on == date(2026, 12, 30)
    assert adv.travel_findings(trips, on=date(2026, 12, 30)) == ()
    refused("eligibility_date_in_future", lambda: adv.travel_findings(
        (adv.TravelInput("west_africa", date(2026, 12, 25), 7),), on=ON))


def test_body_art_setting_and_mucosal_exact() -> None:
    licensed = adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 12, 20), True)
    assert adv.body_art_deferral_days(licensed) == 0
    assert adv.body_art_findings((licensed,), on=ON) == ()
    unlicensed = adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 12, 20), False)
    finding = adv.body_art_findings((unlicensed,), on=ON)[0]
    assert finding.eligible_on == date(2027, 4, 19)
    mucosal = adv.BodyArtInput(adv.BodyArtKind.PIERCING, date(2026, 12, 20), True,
                               mucosal=True)
    assert adv.body_art_findings((mucosal,), on=ON)[0].code == "piercing_mucosal_recent"
    refused("mucosal_only_piercing", lambda: adv.body_art_deferral_days(
        adv.BodyArtInput(adv.BodyArtKind.TATTOO, ON, True, mucosal=True)))


def test_reproductive_intervals_exact() -> None:
    delivered = adv.ReproductiveInput(delivered_on=date(2026, 10, 1),
                                      delivery_mode="caesarean",
                                      weaned_on=date(2026, 12, 10))
    findings = adv.reproductive_findings(delivered, on=ON)
    assert [(f.code, f.eligible_on) for f in findings] == [
        ("recent_delivery", date(2027, 4, 1)),
        ("breastfeeding_recently_ended", date(2027, 1, 7))]
    for weeks, eligible in ((11, date(2026, 12, 29)), (12, date(2027, 3, 1)),
                            (23, date(2027, 3, 1)), (24, date(2027, 6, 1))):
        ended = adv.ReproductiveInput(pregnancy_ended_on=date(2026, 12, 1),
                                      gestation_weeks=weeks)
        assert adv.reproductive_findings(ended, on=ON)[0].eligible_on == eligible
    current = adv.reproductive_findings(
        adv.ReproductiveInput(pregnant=True, breastfeeding=True), on=ON)
    assert [f.kind for f in current] == [adv.FindingKind.OPEN_ENDED] * 2


@pytest.mark.parametrize("entry,code", [
    (adv.ReproductiveInput(pregnant=True, delivered_on=ON,
                           delivery_mode="vaginal"), "conflicting_pregnancy_answer"),
    (adv.ReproductiveInput(breastfeeding=True, weaned_on=ON),
     "conflicting_breastfeeding_answer"),
    (adv.ReproductiveInput(delivered_on=ON), "unknown_delivery_mode"),
    (adv.ReproductiveInput(pregnancy_ended_on=ON),
     "incomplete_pregnancy_end_answer"),
    (adv.ReproductiveInput(pregnancy_ended_on=ON, gestation_weeks=43),
     "implausible_gestation_weeks"),
    (adv.ReproductiveInput(delivered_on=date(2026, 12, 1), delivery_mode="vaginal",
                           weaned_on=date(2026, 11, 1)), "weaned_before_delivery"),
])
def test_reproductive_refusals(entry: adv.ReproductiveInput, code: str) -> None:
    refused(code, lambda: adv.reproductive_findings(entry, on=ON))


def test_cardio_vitals_boundaries_exact() -> None:
    assert adv.cardio_findings(adv.CardioInput(90, 50, 50), on=ON) == ()
    assert adv.cardio_findings(adv.CardioInput(180, 100, 100), on=ON) == ()
    low = adv.cardio_findings(adv.CardioInput(89, 60), on=ON)[0]
    assert low.code == "blood_pressure_out_of_range"
    assert low.kind is adv.FindingKind.OPEN_ENDED
    severe = adv.cardio_findings(adv.CardioInput(200, 90), on=ON)[0]
    assert severe.code == "blood_pressure_severe"
    assert adv.cardio_findings(adv.CardioInput(pulse_bpm=49), on=ON)[0].code == (
        "pulse_out_of_range")
    assert adv.cardio_findings(adv.CardioInput(pulse_bpm=40, athlete=True), on=ON) == ()
    assert adv.cardio_findings(adv.CardioInput(pulse_bpm=39, athlete=True),
                               on=ON)[0].code == "pulse_out_of_range"


def test_cardio_history_windows_exact() -> None:
    infarction = adv.cardio_findings(
        adv.CardioInput(history=("myocardial_infarction",)), on=ON)[0]
    assert infarction.kind is adv.FindingKind.PERMANENT
    stent = adv.cardio_findings(adv.CardioInput(
        history=("coronary_stent",), last_event_on=date(2026, 6, 1)), on=ON)[0]
    assert stent.eligible_on == date(2027, 6, 1)
    cleared = adv.CardioInput(history=("recent_chest_pain",),
                              last_event_on=date(2026, 11, 26))
    assert adv.cardio_findings(cleared, on=ON) == ()
    open_ended = adv.cardio_findings(
        adv.CardioInput(history=("uncontrolled_hypertension",)), on=ON)[0]
    assert open_ended.kind is adv.FindingKind.OPEN_ENDED


@pytest.mark.parametrize("entry,code", [
    (adv.CardioInput(systolic_mmhg=120), "incomplete_blood_pressure"),
    (adv.CardioInput(80, 90), "implausible_blood_pressure"),
    (adv.CardioInput(300, 90), "implausible_systolic"),
    (adv.CardioInput(pulse_bpm=250), "implausible_pulse"),
    (adv.CardioInput(history=("murmur",)), "unknown_cardio_history"),
    (adv.CardioInput(history=("cardiac_surgery",)), "incomplete_cardio_history"),
])
def test_cardio_refusals(entry: adv.CardioInput, code: str) -> None:
    refused(code, lambda: adv.cardio_findings(entry, on=ON))


def test_ira_scoring_exact_bands() -> None:
    assert adv.IRA_MAX_SCORE == 280
    empty = adv.score_ira(())
    assert (empty.score, empty.band, empty.deferral_days) == (0, "standard", 0)
    assert str(empty.score_fraction) == "0"
    enhanced = adv.score_ira(("new_partner_3m", "new_partner_3m"))
    assert (enhanced.score, enhanced.band) == (10, "enhanced_testing")
    assert str(enhanced.score_fraction) == "1/28"
    standard = adv.score_ira(("anal_sex_without_condom_3m", "new_partner_3m"))
    assert (standard.score, standard.band, standard.deferral_days) == (
        35, "defer_standard", 90)
    extended = adv.score_ira(("sex_for_money_or_drugs", "chemsex_3m",
                              "multiple_partners_3m"))
    assert (extended.score, extended.band, extended.deferral_days) == (
        65, "defer_extended", 182)
    assert extended.contributing == ("sex_for_money_or_drugs", "chemsex_3m",
                                     "multiple_partners_3m")
    refused("unknown_ira_answer", lambda: adv.score_ira(("smoking",)))


def test_ira_hard_floors_and_permanent() -> None:
    # 40 points alone is the standard band; the hard floor agrees.
    partner = adv.score_ira(("partner_hiv_positive",))
    assert (partner.score, partner.deferral_days) == (40, 90)
    permanent = adv.score_ira(("injecting_drug_use_ever", "new_partner_3m"))
    assert (permanent.score, permanent.band, permanent.deferral_days) == (
        60, "permanent", None)
    result, findings = adv.ira_findings(("injecting_drug_use_ever",), None, on=ON)
    assert findings[0].kind is adv.FindingKind.PERMANENT
    assert result.band == "permanent"


def test_ira_finding_dates_and_anchor_required() -> None:
    result, findings = adv.ira_findings(
        ("recent_sti_3m", "new_partner_3m"), date(2026, 11, 1), on=ON)
    assert result.deferral_days == 90
    assert findings[0].eligible_on == date(2027, 1, 30)
    cleared = adv.ira_findings(("recent_sti_3m",), date(2026, 9, 25), on=ON)
    assert cleared[1] == ()
    refused("incomplete_ira_answer",
            lambda: adv.ira_findings(("recent_sti_3m",), None, on=ON))


def test_decision_eligible_and_enhanced_testing() -> None:
    decision = adv.assess_adv(adv.AdvInput(ira_answers=("new_partner_3m",)), on=ON)
    assert decision.eligible and decision.decision is adv.AdvDecisionKind.ELIGIBLE
    assert decision.earliest_eligible_on == ON and decision.reassess_on is None
    assert decision.ira.band == "enhanced_testing" and decision.findings == ()


def test_decision_latest_window_governs() -> None:
    entry = adv.AdvInput(
        medications=(adv.MedicationUseAdv("isotretinoin", date(2026, 12, 1)),),
        travel=(adv.TravelInput("south_asia", date(2026, 12, 20), 14),),
        body_art=(adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 11, 1), False),))
    decision = adv.assess_adv(entry, on=ON)
    assert decision.decision is adv.AdvDecisionKind.DEFERRED_TEMPORARY
    # Tattoo 2026-11-01 + 120 days beats drug (Dec 31) and travel (Jan 19).
    assert decision.earliest_eligible_on == date(2027, 3, 1)
    assert decision.reassess_on == date(2027, 3, 1)
    assert decision.finding_codes == (
        "medication_isotretinoin", "malaria_travel_south_asia", "tattoo_recent")
    assert decision.category_counts() == (
        ("medication", 1), ("travel", 1), ("body_art", 1))


def test_decision_permanent_dominates_and_open_reviews() -> None:
    permanent = adv.assess_adv(adv.AdvInput(
        medications=(adv.MedicationUseAdv("etretinate", date(2020, 1, 1)),),
        travel=(adv.TravelInput("west_africa", date(2026, 12, 20), 14),)), on=ON)
    assert permanent.permanent and permanent.earliest_eligible_on is None
    assert permanent.reassess_on is None and len(permanent.findings) == 2
    review = adv.assess_adv(adv.AdvInput(
        reproductive=adv.ReproductiveInput(breastfeeding=True),
        travel=(adv.TravelInput("west_africa", date(2026, 12, 20), 14),)), on=ON)
    assert review.decision is adv.AdvDecisionKind.REVIEW_REQUIRED
    # Review is the later of 28 days (2027-01-21) and travel clearance.
    assert review.reassess_on == date(2027, 3, 20)
    assert review.earliest_eligible_on is None


def test_duplicate_answers_merge_to_latest() -> None:
    uses = (adv.MedicationUseAdv("warfarin", date(2026, 12, 20)),
            adv.MedicationUseAdv("warfarin", date(2026, 12, 1)))
    assert adv.medication_findings(uses, on=ON)[0].eligible_on == date(2026, 12, 27)
    still = (*uses, adv.MedicationUseAdv("warfarin", still_taking=True))
    assert adv.medication_findings(still, on=ON)[0].kind is adv.FindingKind.OPEN_ENDED
    trips = (adv.TravelInput("south_asia", date(2026, 12, 1), 14,
                             fever_after_return=True, prophylaxis_completed=False),)
    detail = adv.travel_findings(trips, on=ON)[0].detail
    assert "fever after return" in detail and "prophylaxis course incomplete" in detail
    art = (adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 1, 1), False),
           adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 12, 1), False),
           adv.BodyArtInput(adv.BodyArtKind.TATTOO, date(2026, 11, 1), False))
    findings = adv.body_art_findings(art, on=ON)
    assert [f.anchor_on for f in findings] == [date(2026, 12, 1)]
    refused("incomplete_delivery_answer", lambda: adv.reproductive_findings(
        adv.ReproductiveInput(delivery_mode="vaginal"), on=ON))
