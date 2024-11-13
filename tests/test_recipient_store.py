"""Recipient registration and transfusion recording against issued units."""

from datetime import timedelta

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from order_helpers import PLACED_AT, issued_order, seed_available_unit
from veinline.blood import BloodGroup, ComponentType
from veinline.recipient_store import RecipientStore
from veinline.recipients import Recipient, TransfusionOutcome, TransfusionRecord
from veinline.store import Store

TRANSFUSED_AT = PLACED_AT + timedelta(hours=4)


def register(store: Store, ref: str = "PAT-77", group: BloodGroup = BloodGroup.A_POS,
             **flags: object) -> Recipient:
    recipient = Recipient(ref, group, PLACED_AT, "ignored", **flags)  # type: ignore[arg-type]
    return RecipientStore(store).register_recipient(recipient, actor=ACTOR)


def record(store: Store, unit_id: str = "U-1", ref: str = "PAT-77",
           **changes: object) -> TransfusionRecord:
    options: dict[str, object] = {"actor": ACTOR, "transfused_at": TRANSFUSED_AT,
                                  "volume_ml": 250}
    options.update(changes)
    return RecipientStore(store).record_transfusion(unit_id, ref, **options)  # type: ignore[arg-type]


def test_register_get_list_and_audit(store: Store) -> None:
    stored = register(store, antibody_history=True, known_antibodies=("K",))
    register(store, "PAT-88", BloodGroup.O_NEG)
    recipients = RecipientStore(store)
    assert stored.registered_by == ACTOR
    assert recipients.get_recipient("PAT-77").known_antibodies == ("K",)
    assert [item.recipient_ref for item in recipients.list_recipients()] == ["PAT-77", "PAT-88"]
    assert [item.recipient_ref for item in
            recipients.list_recipients(antibody_history=True)] == ["PAT-77"]
    assert recipients.list_recipients(blood_group=BloodGroup.B_POS) == ()
    audit = store.query_one("SELECT actor, detail FROM audit_log"
                            " WHERE action = 'recipient.register' AND entity_id = 'PAT-77'")
    assert audit is not None and audit["actor"] == ACTOR and "antibodies: K" in audit["detail"]
    refused("duplicate_recipient", lambda: register(store))
    refused("recipient_not_found", lambda: recipients.get_recipient("PAT-404"))
    refused("blank_actor", lambda: RecipientStore(store).register_recipient(
        Recipient("PAT-99", BloodGroup.A_POS, PLACED_AT, ACTOR), actor=" "))


def test_record_transfusion_derives_issue_chain(store: Store) -> None:
    issued_order(store)
    register(store)
    outcome = record(store)
    assert outcome.transfusion_id == "TXN-U-1"
    assert (outcome.hospital_id, outcome.order_id, outcome.issue_id) == ("H-1", "ORD-1", "ISS-1")
    assert outcome.allocation_id == "AL-ORD-1-L1-1"
    assert outcome.recorded_by == ACTOR
    recipients = RecipientStore(store)
    assert [item.unit_id for item in recipients.recipient_history("PAT-77")] == ["U-1"]
    assert [item.unit_id for item in recipients.list_transfusions(hospital_id="H-1")] == ["U-1"]
    assert recipients.list_transfusions(outcome=TransfusionOutcome.STOPPED) == ()
    audit = store.query_one("SELECT detail FROM audit_log WHERE action = 'transfusion.record'")
    assert audit is not None and audit["detail"] == "U-1 to PAT-77 at H-1: completed 250ml"


@pytest.mark.parametrize(("unit_id", "ref", "changes", "code"), [
    ("U-404", "PAT-77", {}, "unit_not_found"),
    ("U-1", "PAT-404", {}, "recipient_not_found"),
    ("U-1", "PAT-77", {"transfused_at": PLACED_AT + timedelta(hours=1)},
     "transfusion_before_issue"),
    ("U-1", "PAT-77", {"volume_ml": 281}, "volume_exceeds_unit"),
    ("U-1", "PAT-77", {"outcome": TransfusionOutcome.ADVERSE_SUSPECTED},
     "outcome_notes_required"),
    ("U-1", "PAT-99", {}, "recipient_mismatch"),
])
def test_record_transfusion_refusals(store: Store, unit_id: str, ref: str,
                                     changes: dict[str, object], code: str) -> None:
    issued_order(store)
    register(store)
    register(store, "PAT-99")
    refused(code, lambda: record(store, unit_id, ref, **changes))
    assert RecipientStore(store).list_transfusions() == ()


def test_unissued_and_repeat_units_refused(store: Store) -> None:
    issued_order(store)
    register(store)
    seed_available_unit(store, "U-9")
    refused("unit_not_issued", lambda: record(store, "U-9"))
    record(store)
    refused("unit_already_transfused", lambda: record(store))


def test_group_incompatible_recipient_refused(store: Store) -> None:
    issued_order(store)
    register(store, group=BloodGroup.B_NEG)
    refused("transfusion_group_incompatible", lambda: record(store))


def test_transfusion_after_expiry_refused(store: Store) -> None:
    issued_order(store)
    register(store)
    refused("transfusion_after_expiry",
            lambda: record(store, transfused_at=PLACED_AT + timedelta(days=30)))


def test_adverse_outcome_recorded_with_notes(store: Store) -> None:
    issued_order(store)
    register(store)
    outcome = record(store, outcome=TransfusionOutcome.ADVERSE_SUSPECTED, volume_ml=60,
                     notes="febrile reaction, sample sent to laboratory")
    assert outcome.outcome is TransfusionOutcome.ADVERSE_SUSPECTED
    history = RecipientStore(store).recipient_history("PAT-77")
    assert history[0].volume_ml == 60
    refused("recipient_not_found",
            lambda: RecipientStore(store).recipient_history("PAT-404"))


def test_unit_trace_full_chain(store: Store) -> None:
    issued_order(store)
    seed_available_unit(store, "U-1B")
    store.execute("UPDATE component_units SET donation_id = 'DON-U-1' WHERE unit_id = 'U-1B'")
    register(store)
    record(store)
    trace = RecipientStore(store).unit_trace("U-1")
    assert (trace.donation_id, trace.donor_id) == ("DON-U-1", "D-1")
    assert trace.donation_components == ("U-1", "U-1B")
    assert trace.component_type is ComponentType.RED_CELLS
    assert (trace.allocation_id, trace.order_id, trace.hospital_id) == \
        ("AL-ORD-1-L1-1", "ORD-1", "H-1")
    assert trace.issue_id == "ISS-1" and trace.issued_at == PLACED_AT + timedelta(hours=2)
    assert (trace.recipient_ref, trace.transfusion_id) == ("PAT-77", "TXN-U-1")
    assert trace.transfused_at == TRANSFUSED_AT
    assert trace.outcome is TransfusionOutcome.COMPLETED


def test_unit_trace_partial_chain_and_unknown(store: Store) -> None:
    seed_available_unit(store, "U-9")
    trace = RecipientStore(store).unit_trace("U-9")
    assert trace.donor_id == "D-1" and trace.allocation_id is None
    assert trace.issue_id is None and trace.recipient_ref is None
    refused("unit_not_found", lambda: RecipientStore(store).unit_trace("U-404"))


def test_donor_trace_forward_to_recipients(store: Store) -> None:
    issued_order(store)
    register(store)
    record(store)
    trace = RecipientStore(store).donor_trace("D-1")
    assert [(entry.unit_id, entry.recipient_ref) for entry in trace.entries] == \
        [("U-1", "PAT-77"), ("U-2", None)]
    assert trace.entries[0].hospital_id == "H-1"
    assert trace.entries[0].transfused_at == TRANSFUSED_AT
    assert trace.entries[1].outcome is None
    store.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    assert RecipientStore(store).donor_trace("D-2").entries == ()
    refused("donor_not_found", lambda: RecipientStore(store).donor_trace("D-404"))
    refused("bad_page", lambda: RecipientStore(store).donor_trace("D-1", limit=0))
