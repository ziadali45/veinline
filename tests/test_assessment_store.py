"""Assessment and deferral repository: side effects and lift rules."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import TODAY, refused
from donation_helpers import assess, collect_on, defer, lift, make_deferral
from veinline.assessment_store import AssessmentStore
from veinline.deferrals import DeferralKind
from veinline.donations import DonationKind
from veinline.store import Store


def test_record_eligible_assessment(store_with_donor: Store) -> None:
    assessments = AssessmentStore(store_with_donor)
    outcome = assess(store_with_donor, haemoglobin_g_l=142)
    assert outcome.assessment_id == "A-1"
    assert outcome.eligibility.eligible
    assert outcome.eligibility.reason_codes == ()
    assert outcome.deferral_id is None
    (record,) = assessments.list_assessments("D-1")
    assert record.eligible and record.haemoglobin_g_l == 142
    assert record.donation_kind is DonationKind.WHOLE_BLOOD
    assert record.assessed_on == TODAY and record.reassess_on is None
    trail = store_with_donor.audit_trail("assessment", "A-1")
    assert [(row["action"], row["detail"]) for row in trail] == [("assessment.record", "eligible")]
    assert assessments.list_deferrals("D-1") == ()


def test_ineligible_assessment_records_temporary_deferral(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-1", date(2026, 12, 1))
    outcome = assess(store_with_donor, "A-2")
    assert outcome.eligibility.reason_codes == ("whole_blood_interval_not_met",)
    expected_reassess = date(2026, 12, 1) + timedelta(days=84)
    assert outcome.eligibility.reassess_on == expected_reassess
    assert outcome.deferral_id == "A-2-deferral"
    deferral = AssessmentStore(store_with_donor).get_deferral("A-2-deferral")
    assert deferral.kind is DeferralKind.TEMPORARY
    assert deferral.deferred_until == expected_reassess
    assert deferral.reason == "assessment A-2: whole_blood_interval_not_met"
    donor = store_with_donor.get_donor("D-1")
    assert donor.deferred_until == expected_reassess
    assert not donor.permanently_deferred
    actions = [row["action"] for row in store_with_donor.audit_trail("deferral", "A-2-deferral")]
    assert actions == ["deferral.record"]


def test_reassessing_deferred_donor_does_not_stack(store_with_donor: Store) -> None:
    assessments = AssessmentStore(store_with_donor)
    collect_on(store_with_donor, "DON-1", date(2026, 12, 1))
    assert assess(store_with_donor).deferral_id == "A-1-deferral"
    second = assess(store_with_donor, "A-2")
    assert second.deferral_id is None
    assert "temporarily_deferred" in second.eligibility.reason_codes
    assert len(assessments.list_deferrals("D-1")) == 1
    assert [item.assessment_id for item in assessments.list_assessments("D-1")] == [
        "A-1",
        "A-2",
    ]


def test_low_haemoglobin_assessment_has_no_deferral(store_with_donor: Store) -> None:
    outcome = assess(store_with_donor, "A-3", haemoglobin_g_l=118)
    assert outcome.eligibility.reason_codes == ("haemoglobin_below_threshold",)
    assert outcome.eligibility.reassess_on is None
    assert outcome.deferral_id is None
    assert store_with_donor.get_donor("D-1").deferred_until is None


def test_platelet_assessment_uses_platelet_history(store_with_donor: Store) -> None:
    collect_on(store_with_donor, "DON-1", date(2026, 12, 20))
    outcome = assess(store_with_donor, "A-4", kind=DonationKind.PLATELETS)
    assert outcome.eligibility.eligible
    (record,) = AssessmentStore(store_with_donor).list_assessments("D-1")
    assert record.donation_kind is DonationKind.PLATELETS


def test_assessment_refuses_duplicate_and_unknown(store_with_donor: Store) -> None:
    assess(store_with_donor)
    refused("duplicate_assessment", lambda: assess(store_with_donor))
    refused("donor_not_found", lambda: assess(store_with_donor, "A-9", donor_id="D-404"))
    refused("blank_actor", lambda: assess(store_with_donor, "A-8", actor="  "))
    assert len(AssessmentStore(store_with_donor).list_assessments("D-1")) == 1


def test_record_temporary_deferral_updates_donor(store_with_donor: Store) -> None:
    recorded = defer(store_with_donor, make_deferral())
    assert recorded.deferred_until == TODAY + timedelta(days=30)
    donor = store_with_donor.get_donor("D-1")
    assert donor.deferred_until == TODAY + timedelta(days=30)
    assert donor.deferral_reason == "recent travel"
    trail = store_with_donor.audit_trail("deferral", "DEF-1")
    assert trail[0]["detail"] == "temporary: recent travel"
    refused("duplicate_deferral", lambda: defer(store_with_donor, make_deferral()))


def test_permanent_deferral_blocks_temporary_and_lift(store_with_donor: Store) -> None:
    permanent = make_deferral(
        "DEF-P", kind=DeferralKind.PERMANENT, reason="medical exclusion", deferred_until=None
    )
    defer(store_with_donor, permanent)
    donor = store_with_donor.get_donor("D-1")
    assert donor.permanently_deferred and donor.deferred_until is None
    refused("donor_permanently_deferred", lambda: defer(store_with_donor, make_deferral("DEF-T")))
    refused("permanent_deferral_cannot_lift", lambda: lift(store_with_donor, "DEF-P"))
    assert store_with_donor.get_donor("D-1").permanently_deferred


def test_lift_active_deferral_clears_donor_state(store_with_donor: Store) -> None:
    defer(store_with_donor, make_deferral())
    lifted = lift(store_with_donor, "DEF-1", on=TODAY + timedelta(days=5), actor="nurse-2")
    assert lifted.lifted_on == TODAY + timedelta(days=5)
    assert lifted.lifted_by == "nurse-2"
    donor = store_with_donor.get_donor("D-1")
    assert donor.deferred_until is None
    assert donor.deferral_reason == "recent travel"
    actions = [row["action"] for row in store_with_donor.audit_trail("deferral", "DEF-1")]
    assert actions == ["deferral.record", "deferral.lift"]
    refused(
        "deferral_already_lifted",
        lambda: lift(store_with_donor, "DEF-1", on=TODAY + timedelta(days=6)),
    )


def test_lift_expired_or_unknown_deferral(store_with_donor: Store) -> None:
    defer(store_with_donor, make_deferral())
    refused(
        "deferral_not_active",
        lambda: lift(store_with_donor, "DEF-1", on=TODAY + timedelta(days=30)),
    )
    refused("deferral_not_found", lambda: lift(store_with_donor, "DEF-404"))
    assessments = AssessmentStore(store_with_donor)
    refused("deferral_not_found", lambda: assessments.get_deferral("DEF-404"))


def test_lifting_older_deferral_keeps_newer_state(store_with_donor: Store) -> None:
    defer(store_with_donor, make_deferral("DEF-1"))
    defer(
        store_with_donor,
        make_deferral("DEF-2", reason="extended", deferred_until=TODAY + timedelta(days=90)),
    )
    lift(store_with_donor, "DEF-1", on=TODAY + timedelta(days=1))
    donor = store_with_donor.get_donor("D-1")
    assert donor.deferred_until == TODAY + timedelta(days=90)
    assert donor.deferral_reason == "extended"
    records = AssessmentStore(store_with_donor).list_deferrals("D-1")
    assert [item.deferral_id for item in records] == ["DEF-1", "DEF-2"]
    assert records[0].lifted_on == TODAY + timedelta(days=1)
    assert records[1].lifted_on is None


def test_deferral_for_unknown_donor_rolls_back(store: Store) -> None:
    refused("donor_not_found", lambda: defer(store, make_deferral(donor_id="D-404")))
    refused("deferral_not_found", lambda: AssessmentStore(store).get_deferral("DEF-1"))
    assert store.audit_trail("deferral", "DEF-1") == ()
