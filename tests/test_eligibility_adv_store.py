"""Advanced eligibility store: recorded assessments and summary."""

from datetime import date

from conftest import ACTOR, TODAY, make_donor, refused
from veinline import eligibility_adv as adv
from veinline.eligibility_adv_store import EligibilityAdvStore
from veinline.store import Store


def test_migration_v54_tables(store: Store) -> None:
    assert store.schema_version == 54
    tables = {str(row[0]) for row in store.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"eligibility_adv_assessments", "eligibility_adv_findings"} <= tables


def _deferred_entry() -> adv.AdvInput:
    return adv.AdvInput(
        medications=(adv.MedicationUseAdv("dutasteride", date(2026, 12, 1)),),
        ira_answers=("new_partner_3m", "multiple_partners_3m"))


def test_record_deferred_assessment_with_audit(store_with_donor: Store) -> None:
    adv_store = EligibilityAdvStore(store_with_donor)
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


def test_record_refusals_write_nothing(store_with_donor: Store) -> None:
    adv_store = EligibilityAdvStore(store_with_donor)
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
