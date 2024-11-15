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


@pytest.fixture()
def issued(store: Store) -> Store:
    issued_order(store)
    return store


@pytest.fixture()
def registered(issued: Store) -> Store:
    register(issued)
    return issued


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


def test_record_transfusion_derives_issue_chain(registered: Store) -> None:
    outcome = record(registered)
    assert outcome.transfusion_id == "TXN-U-1"
    assert (outcome.hospital_id, outcome.order_id, outcome.issue_id) == ("H-1", "ORD-1", "ISS-1")
    assert outcome.allocation_id == "AL-ORD-1-L1-1"
    assert outcome.recorded_by == ACTOR
    recipients = RecipientStore(registered)
    assert [item.unit_id for item in recipients.recipient_history("PAT-77")] == ["U-1"]
    assert [item.unit_id for item in recipients.list_transfusions(hospital_id="H-1")] == ["U-1"]
    assert recipients.list_transfusions(outcome=TransfusionOutcome.STOPPED) == ()
    audit = registered.query_one("SELECT detail FROM audit_log WHERE action = 'transfusion.record'")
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
def test_record_transfusion_refusals(registered: Store, unit_id: str, ref: str,
                                     changes: dict[str, object], code: str) -> None:
    register(registered, "PAT-99")
    refused(code, lambda: record(registered, unit_id, ref, **changes))
    assert RecipientStore(registered).list_transfusions() == ()


def test_unissued_and_repeat_units_refused(registered: Store) -> None:
    seed_available_unit(registered, "U-9")
    refused("unit_not_issued", lambda: record(registered, "U-9"))
    record(registered)
    refused("unit_already_transfused", lambda: record(registered))


def test_group_incompatible_recipient_refused(issued: Store) -> None:
    register(issued, group=BloodGroup.B_NEG)
    refused("transfusion_group_incompatible", lambda: record(issued))


def test_transfusion_after_expiry_refused(registered: Store) -> None:
    refused("transfusion_after_expiry",
            lambda: record(registered, transfused_at=PLACED_AT + timedelta(days=30)))


def test_adverse_outcome_recorded_with_notes(registered: Store) -> None:
    outcome = record(registered, outcome=TransfusionOutcome.ADVERSE_SUSPECTED, volume_ml=60,
                     notes="febrile reaction, sample sent to laboratory")
    assert outcome.outcome is TransfusionOutcome.ADVERSE_SUSPECTED
    history = RecipientStore(registered).recipient_history("PAT-77")
    assert history[0].volume_ml == 60
    refused("recipient_not_found",
            lambda: RecipientStore(registered).recipient_history("PAT-404"))


def test_unit_trace_full_chain(issued: Store) -> None:
    seed_available_unit(issued, "U-1B")
    issued.execute("UPDATE component_units SET donation_id = 'DON-U-1' WHERE unit_id = 'U-1B'")
    register(issued)
    record(issued)
    trace = RecipientStore(issued).unit_trace("U-1")
    assert (trace.donation_id, trace.donor_id) == ("DON-U-1", "D-1")
    assert trace.donation_components == ("U-1", "U-1B")
    assert trace.unit.component_type is ComponentType.RED_CELLS
    assert (trace.allocation_id, trace.order_id, trace.hospital_id) == \
        ("AL-ORD-1-L1-1", "ORD-1", "H-1")
    assert trace.issue_id == "ISS-1" and trace.issued_at == PLACED_AT + timedelta(hours=2)
    assert trace.transfusion is not None
    assert (trace.transfusion.recipient_ref, trace.transfusion.transfusion_id) == \
        ("PAT-77", "TXN-U-1")
    assert trace.transfusion.transfused_at == TRANSFUSED_AT
    assert trace.transfusion.outcome is TransfusionOutcome.COMPLETED


def test_unit_trace_partial_chain_and_unknown(store: Store) -> None:
    seed_available_unit(store, "U-9")
    trace = RecipientStore(store).unit_trace("U-9")
    assert trace.donor_id == "D-1" and trace.allocation_id is None
    assert trace.issue_id is None and trace.transfusion is None
    refused("unit_not_found", lambda: RecipientStore(store).unit_trace("U-404"))


def test_donor_trace_forward_to_recipients(registered: Store) -> None:
    record(registered)
    trace = RecipientStore(registered).donor_trace("D-1")
    recipients = [entry.transfusion.recipient_ref if entry.transfusion else None
                  for entry in trace.entries]
    assert [(entry.unit_id, ref) for entry, ref in zip(trace.entries, recipients, strict=True)] == \
        [("U-1", "PAT-77"), ("U-2", None)]
    assert trace.entries[0].transfusion is not None
    assert trace.entries[0].transfusion.hospital_id == "H-1"
    assert trace.entries[0].transfusion.transfused_at == TRANSFUSED_AT
    assert trace.entries[1].transfusion is None
    registered.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    assert RecipientStore(registered).donor_trace("D-2").entries == ()
    refused("donor_not_found", lambda: RecipientStore(registered).donor_trace("D-404"))
    refused("bad_page", lambda: RecipientStore(registered).donor_trace("D-1", limit=0))
