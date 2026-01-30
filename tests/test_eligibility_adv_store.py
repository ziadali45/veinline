"""Advanced eligibility store: recorded assessments and summary."""

from datetime import date

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from veinline import eligibility_adv as adv
from veinline.eligibility_adv_store import EligibilityAdvStore
from veinline.store import Store


def test_migration_v54_tables(store: Store) -> None:
    assert store.schema_version == 54
    tables = {str(row[0]) for row in store.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"eligibility_adv_assessments", "eligibility_adv_findings"} <= tables


@pytest.fixture()
def adv_store(store_with_donor: Store) -> EligibilityAdvStore:
    return EligibilityAdvStore(store_with_donor)


def _deferred_entry() -> adv.AdvInput:
    return adv.AdvInput(
        medications=(adv.MedicationUseAdv("dutasteride", date(2026, 12, 1)),),
        ira_answers=("new_partner_3m", "multiple_partners_3m"))


def test_record_deferred_assessment_with_audit(
        store_with_donor: Store, adv_store: EligibilityAdvStore) -> None:
    result = adv_store.record_assessment("EA-1", "D-1", _deferred_entry(), on=TODAY,
                                         notes=" clinic ", actor=ACTOR)
    record = result.record
    assert record.decision is adv.AdvDecisionKind.DEFERRED_TEMPORARY
    assert record.eligible is False and record.permanent is False
    assert record.earliest_eligible_on == date(2027, 5, 30)
    assert record.ira_score == 25 and str(record.ira_fraction) == "5/56"
    assert record.finding_codes == ("medication_dutasteride",)
    assert record.notes == "clinic" and record.actor == ACTOR
    findings = adv_store.list_findings("EA-1")
    assert [(f.code, f.category, f.eligible_on) for f in findings] == [
        ("medication_dutasteride", "medication", date(2027, 5, 30))]
    audit = store_with_donor.query(
        "SELECT actor, action, entity_id FROM audit_log"
        " WHERE action = 'eligibility_adv.assessed'")
    assert [(row[0], row[1], row[2]) for row in audit] == [
        (ACTOR, "eligibility_adv.assessed", "EA-1")]
    assert adv_store.get_assessment("EA-1") == record
    assert [r.assessment_id for r in adv_store.list_assessments(donor_id="D-1")] == [
        "EA-1"]
    assert adv_store.list_assessments(
        decision=adv.AdvDecisionKind.ELIGIBLE) == ()


def test_record_refusals_write_nothing(
        store_with_donor: Store, adv_store: EligibilityAdvStore) -> None:
    adv_store.record_assessment("EA-1", "D-1", adv.AdvInput(), on=TODAY, actor=ACTOR)
    refused("duplicate_assessment", lambda: adv_store.record_assessment(
        "EA-1", "D-1", adv.AdvInput(), on=TODAY, actor=ACTOR))
    refused("donor_not_found", lambda: adv_store.record_assessment(
        "EA-2", "D-9", adv.AdvInput(), on=TODAY, actor=ACTOR))
    refused("unknown_medication", lambda: adv_store.record_assessment(
        "EA-3", "D-1", adv.AdvInput(
            medications=(adv.MedicationUseAdv("caffeine", TODAY),)),
        on=TODAY, actor=ACTOR))
    refused("blank_actor", lambda: adv_store.record_assessment(
        "EA-4", "D-1", adv.AdvInput(), on=TODAY, actor=" "))
    refused("assessment_not_found", lambda: adv_store.get_assessment("EA-9"))
    assert [r.assessment_id for r in adv_store.list_assessments()] == ["EA-1"]
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    eligible = adv_store.record_assessment("EA-5", "D-2", adv.AdvInput(), on=TODAY,
                                           actor=ACTOR)
    assert eligible.record.eligible is True
    assert eligible.record.earliest_eligible_on == TODAY


def test_summary_latest_per_donor_exact(
        store_with_donor: Store, adv_store: EligibilityAdvStore) -> None:
    empty = adv_store.summary(on=TODAY)
    assert empty.assessments == 0 and empty.eligible_fraction is None
    adv_store.record_assessment("EA-1", "D-1", _deferred_entry(), on=TODAY,
                                actor=ACTOR)
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    adv_store.record_assessment("EA-2", "D-2", adv.AdvInput(
        reproductive=adv.ReproductiveInput(pregnant=True)), on=TODAY, actor=ACTOR)
    store_with_donor.add_donor(make_donor("D-3"), actor=ACTOR, today=TODAY)
    adv_store.record_assessment("EA-3", "D-3", adv.AdvInput(), on=TODAY, actor=ACTOR)
    # A later eligible row supersedes D-1's deferral as latest standing.
    adv_store.record_assessment("EA-4", "D-1", adv.AdvInput(),
                                on=date(2027, 6, 1), actor=ACTOR)
    summary = adv_store.summary(on=date(2027, 1, 21))
    # EA-4 (2027-06-01) is after the as-of date and does not count yet.
    assert (summary.assessments, summary.donors_assessed) == (3, 3)
    assert (summary.eligible_latest, summary.deferred_latest) == (1, 2)
    assert (summary.permanent_latest, summary.review_latest) == (0, 1)
    assert str(summary.eligible_fraction) == "1/3"
    # D-2's review date (2027-01-21) has arrived; D-1 is still upcoming.
    assert summary.due_reassessment == 1
    assert [r.donor_id for r in summary.upcoming] == ["D-1"]
    assert dict(summary.decision_counts) == {
        "deferred_temporary": 1, "eligible": 1, "review_required": 1}
    assert dict(summary.category_counts) == {"medication": 1, "reproductive": 1}
    earlier = adv_store.summary(on=TODAY)
    assert earlier.due_reassessment == 0
    assert [r.donor_id for r in earlier.upcoming] == ["D-2", "D-1"]
