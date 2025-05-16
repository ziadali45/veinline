"""MTP store: activation lifecycle, overrides, and audit."""

from datetime import timedelta
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from veinline import mtp
from veinline.mtp_store import MtpStore
from veinline.store import Store

CRITICAL = mtp.ActivationAssessment("PAT-1", mtp.Mechanism.PENETRATING, 80, 130, True)
CALM = mtp.ActivationAssessment("PAT-2", mtp.Mechanism.BLUNT, 120, 70, False)


def test_activate_meeting_criteria_records_score(store: Store) -> None:
    activation = MtpStore(store).activate(CRITICAL, activation_id="MTP-1",
                                          actor=ACTOR, at=NOW)
    assert activation.status is mtp.ActivationStatus.ACTIVE
    assert activation.abc_score == 4 and activation.shock_index == Fraction(13, 8)
    assert activation.activated_by == ACTOR and activation.override_reason == ""
    rows = store.query("SELECT action, entity_id FROM audit_log")
    assert [(row[0], row[1]) for row in rows] == [("mtp_activation.activate", "MTP-1")]


def test_activate_below_criteria_needs_override(store: Store) -> None:
    mtp_store = MtpStore(store)
    refused("activation_criteria_not_met",
            lambda: mtp_store.activate(CALM, activation_id="MTP-2", actor=ACTOR, at=NOW))
    activation = mtp_store.activate(CALM, activation_id="MTP-2", actor=ACTOR, at=NOW,
                                    override_reason="surgeon judgement, expanding haematoma")
    assert activation.abc_score == 0
    assert activation.override_reason.startswith("surgeon judgement")


def test_duplicate_id_and_second_active_for_patient_refused(store: Store) -> None:
    mtp_store = MtpStore(store)
    mtp_store.activate(CRITICAL, activation_id="MTP-1", actor=ACTOR, at=NOW)
    refused("duplicate_mtp_activation",
            lambda: mtp_store.activate(CALM, activation_id="MTP-1", actor=ACTOR, at=NOW,
                                       override_reason="x"))
    refused("duplicate_active_activation",
            lambda: mtp_store.activate(CRITICAL, activation_id="MTP-9", actor=ACTOR, at=NOW))
    refused("blank_actor",
            lambda: mtp_store.activate(CALM, activation_id="MTP-3", actor=" ", at=NOW,
                                       override_reason="x"))
    refused("mtp_activation_not_found", lambda: mtp_store.get_activation("MTP-404"))


def test_deactivate_requires_recovery_or_override(store: Store) -> None:
    mtp_store = MtpStore(store)
    mtp_store.activate(CRITICAL, activation_id="MTP-1", actor=ACTOR, at=NOW)
    refused("deactivation_criteria_not_met", lambda: mtp_store.deactivate(
        "MTP-1", actor=ACTOR, bleeding_controlled=False, systolic_bp=85, heart_rate=125,
        at=NOW + timedelta(hours=1)))
    done = mtp_store.deactivate("MTP-1", actor=ACTOR, bleeding_controlled=True,
                                systolic_bp=115, heart_rate=88,
                                at=NOW + timedelta(hours=2))
    assert done.status is mtp.ActivationStatus.DEACTIVATED
    assert done.deactivation_reason == "recovery criteria met"
    assert done.deactivated_by == ACTOR
    refused("mtp_already_deactivated", lambda: mtp_store.deactivate(
        "MTP-1", actor=ACTOR, bleeding_controlled=True, systolic_bp=115, heart_rate=88))
    # The patient may be activated again once the first episode closed.
    again = mtp_store.activate(CRITICAL, activation_id="MTP-2", actor=ACTOR,
                               at=NOW + timedelta(hours=3))
    assert again.status is mtp.ActivationStatus.ACTIVE
    listed = mtp_store.list_activations(patient_ref="PAT-1")
    assert [item.activation_id for item in listed] == ["MTP-1", "MTP-2"]
