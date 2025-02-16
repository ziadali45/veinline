"""Screening persistence: derived deferrals and history."""

from __future__ import annotations

from datetime import date

from conftest import ACTOR, TODAY, refused
from veinline.assessment_store import AssessmentStore
from veinline.deferral_rule_store import DeferralRuleStore, RecordedScreening
from veinline.deferral_rules import (
    CATALOGUE_VERSION,
    MedicationClass,
    MedicationUse,
    RiskExposure,
    RiskExposureKind,
    ScreeningAnswers,
)
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.store import Store


def screen(store: Store, screening_id: str = "SCR-1",
           answers: ScreeningAnswers | None = None) -> RecordedScreening:
    return DeferralRuleStore(store).record_screening(
        screening_id, "D-1", TODAY, answers or ScreeningAnswers(), actor=ACTOR)


def test_record_eligible_screening_creates_no_deferral(store_with_donor: Store) -> None:
    recorded = screen(store_with_donor)
    assert recorded.outcome.eligible and recorded.deferral_id is None
    assert recorded.answers == ScreeningAnswers()
    assert AssessmentStore(store_with_donor).list_deferrals("D-1") == ()
    trail = store_with_donor.audit_trail("screening", "SCR-1")
    assert [(row["action"], row["detail"]) for row in trail] == [
        ("screening.record", "eligible")]


def test_dated_findings_derive_one_temporary_deferral(store_with_donor: Store) -> None:
    answers = ScreeningAnswers(
        tattoo_on=date(2026, 9, 1),
        medications=(MedicationUse(MedicationClass.ANTIBIOTIC, date(2026, 12, 20)),))
    recorded = screen(store_with_donor, answers=answers)
    assert recorded.deferral_id == "SCR-1-deferral"
    assert recorded.outcome.earliest_eligible_on == date(2026, 12, 30)
    deferral = AssessmentStore(store_with_donor).get_deferral("SCR-1-deferral")
    assert deferral.kind is DeferralKind.TEMPORARY
    assert deferral.deferred_until == date(2026, 12, 30)
    assert deferral.reason == (
        "screening SCR-1: medication_antibiotic_washout,tattoo_recent")
    donor = store_with_donor.get_donor("D-1")
    assert donor.deferred_until == date(2026, 12, 30) and not donor.permanently_deferred
    fetched = DeferralRuleStore(store_with_donor).get_screening("SCR-1")
    assert fetched.answers == answers
    assert fetched.outcome.rule_codes == recorded.outcome.rule_codes
    assert fetched.deferral_id == "SCR-1-deferral"


def test_permanent_finding_derives_permanent_deferral(store_with_donor: Store) -> None:
    answers = ScreeningAnswers(
        risk_exposures=(RiskExposure(RiskExposureKind.INJECTING_DRUG_USE),))
    recorded = screen(store_with_donor, answers=answers)
    assert recorded.outcome.permanent and recorded.outcome.reassess_on is None
    deferral = AssessmentStore(store_with_donor).get_deferral("SCR-1-deferral")
    assert deferral.kind is DeferralKind.PERMANENT and deferral.deferred_until is None
    assert store_with_donor.get_donor("D-1").permanently_deferred


def test_open_ended_finding_defers_until_review_date(store_with_donor: Store) -> None:
    recorded = screen(store_with_donor, answers=ScreeningAnswers(pregnant=True))
    assert recorded.outcome.earliest_eligible_on is None
    assert recorded.outcome.reassess_on == date(2027, 1, 21)
    deferral = AssessmentStore(store_with_donor).get_deferral("SCR-1-deferral")
    assert deferral.deferred_until == date(2027, 1, 21)


def test_screening_does_not_stack_on_longer_existing_deferral(
        store_with_donor: Store) -> None:
    AssessmentStore(store_with_donor).record_deferral(DonorDeferral(
        "DEF-1", "D-1", DeferralKind.TEMPORARY, "earlier decision", TODAY, ACTOR,
        deferred_until=date(2027, 6, 1)), actor=ACTOR)
    recorded = screen(store_with_donor, answers=ScreeningAnswers(tattoo_on=date(2026, 9, 1)))
    assert recorded.deferral_id is None
    assert not recorded.outcome.eligible
    assert len(AssessmentStore(store_with_donor).list_deferrals("D-1")) == 1
    assert store_with_donor.get_donor("D-1").deferred_until == date(2027, 6, 1)


def test_screening_of_permanently_deferred_donor_stacks_nothing(
        store_with_donor: Store) -> None:
    AssessmentStore(store_with_donor).record_deferral(DonorDeferral(
        "DEF-1", "D-1", DeferralKind.PERMANENT, "medical decision", TODAY, ACTOR), actor=ACTOR)
    recorded = screen(store_with_donor, answers=ScreeningAnswers(tattoo_on=date(2026, 12, 1)))
    assert recorded.deferral_id is None
    assert len(AssessmentStore(store_with_donor).list_deferrals("D-1")) == 1


def test_permanent_screening_overrides_temporary_deferral(store_with_donor: Store) -> None:
    AssessmentStore(store_with_donor).record_deferral(DonorDeferral(
        "DEF-1", "D-1", DeferralKind.TEMPORARY, "short wait", TODAY, ACTOR,
        deferred_until=date(2027, 1, 1)), actor=ACTOR)
    answers = ScreeningAnswers(
        risk_exposures=(RiskExposure(RiskExposureKind.ORGAN_TRANSPLANT),))
    recorded = screen(store_with_donor, answers=answers)
    assert recorded.deferral_id == "SCR-1-deferral"
    assert store_with_donor.get_donor("D-1").permanently_deferred


def test_history_is_in_screened_order_with_findings(store_with_donor: Store) -> None:
    screen(store_with_donor, "SCR-2", ScreeningAnswers(tattoo_on=date(2026, 12, 1)))
    DeferralRuleStore(store_with_donor).record_screening(
        "SCR-1", "D-1", date(2026, 12, 20), ScreeningAnswers(), actor=ACTOR, notes=" intake ")
    history = DeferralRuleStore(store_with_donor).screening_history("D-1")
    assert [item.screening_id for item in history] == ["SCR-1", "SCR-2"]
    assert history[0].notes == "intake" and history[0].outcome.eligible
    assert history[1].outcome.rule_codes == ("tattoo_recent",)
    page = DeferralRuleStore(store_with_donor).screening_history("D-1", limit=1, offset=1)
    assert [item.screening_id for item in page] == ["SCR-2"]


def test_record_screening_refusals(store_with_donor: Store) -> None:
    screen(store_with_donor)
    refused("duplicate_screening", lambda: screen(store_with_donor))
    refused("donor_not_found", lambda: DeferralRuleStore(store_with_donor).record_screening(
        "SCR-9", "D-404", TODAY, ScreeningAnswers(), actor=ACTOR))
    refused("invalid_screening_id", lambda: screen(store_with_donor, "bad id!"))
    refused("blank_actor", lambda: DeferralRuleStore(store_with_donor).record_screening(
        "SCR-9", "D-1", TODAY, ScreeningAnswers(), actor=" "))
    refused("screening_date_in_future", lambda: screen(
        store_with_donor, "SCR-9", ScreeningAnswers(tattoo_on=date(2026, 12, 25))))
    refused("screening_not_found",
            lambda: DeferralRuleStore(store_with_donor).get_screening("SCR-404"))
    refused("donor_not_found",
            lambda: DeferralRuleStore(store_with_donor).screening_history("D-404"))
    # Nothing from the refused recordings was persisted.
    assert len(DeferralRuleStore(store_with_donor).screening_history("D-1")) == 1


def test_questions_and_catalogue_listing(store: Store) -> None:
    rules = DeferralRuleStore(store)
    assert [q.question_id for q in rules.questions()] == [
        "malaria_travel", "medication", "tattoo", "piercing", "surgery", "pregnancy",
        "breastfeeding", "illness", "vaccination", "risk_exposure"]
    version, catalogue = rules.rules_catalogue()
    assert version == CATALOGUE_VERSION and len(catalogue) == 30
