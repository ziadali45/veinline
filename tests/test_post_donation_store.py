"""Post-donation persistence: intake checks and component states."""

from __future__ import annotations

from datetime import date, datetime, timezone

from conftest import ACTOR, audit_values, refused, seed_donation, seed_unit
from haemovigilance_helpers import seed_allocation, seed_issue
from order_helpers import make_hospital
from veinline import post_donation as pd
from veinline.post_donation_store import PostDonationStore
from veinline.store import Store
from veinline.timeutil import format_datetime

AT = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
DONATED = date(2026, 12, 20)  # seed_donation collects four days before NOW


def make_report(report_id: str = "PDI-1", **changes: object) -> pd.PdiReport:
    values: dict[str, object] = {
        "report_id": report_id, "donor_id": "D-1", "donation_id": "DON-1",
        "donated_on": DONATED, "reported_at": AT, "onset_on": date(2026, 12, 23),
        "category": pd.PdiCategory.ILLNESS, "details": "fever since Tuesday",
        "channel": pd.ReporterChannel.PHONE}
    values.update(changes)
    return pd.PdiReport(**values)  # type: ignore[arg-type]


def seeded(store: Store) -> PostDonationStore:
    seed_donation(store)
    return PostDonationStore(store)


def test_intake_records_and_audits_without_details(store: Store) -> None:
    area = seeded(store)
    stored = area.report(make_report(), at=AT, actor=ACTOR)
    assert stored.status is pd.CaseStatus.RECEIVED and stored.actor == ACTOR
    assert area.get("PDI-1") == stored
    assert [item.report_id for item in area.list_reports()] == ["PDI-1"]
    assert area.list_reports(status=pd.CaseStatus.TRIAGED) == ()
    assert area.list_reports(donor_id="D-1",
                             category=pd.PdiCategory.ILLNESS)[0] == stored
    details = audit_values(store, "detail")
    assert not any("fever" in str(detail) for detail in details)
    assert audit_values(store, "action")[-1] == "post_donation.reported"


def test_intake_refusals(store: Store) -> None:
    area = seeded(store)
    area.report(make_report(), at=AT, actor=ACTOR)
    refused("duplicate_pdi_report",
            lambda: area.report(make_report(), at=AT, actor=ACTOR))
    refused("pdi_report_not_received", lambda: area.report(
        make_report("PDI-2", status=pd.CaseStatus.TRIAGED), at=AT, actor=ACTOR))
    refused("donor_not_found", lambda: area.report(
        make_report("PDI-2", donor_id="D-9"), at=AT, actor=ACTOR))
    refused("donation_not_found", lambda: area.report(
        make_report("PDI-2", donation_id="DON-9"), at=AT, actor=ACTOR))
    seed_donation(store, "DON-2", donor_id="D-2")
    refused("pdi_donation_donor_mismatch", lambda: area.report(
        make_report("PDI-2", donation_id="DON-2"), at=AT, actor=ACTOR))
    refused("pdi_donation_date_mismatch", lambda: area.report(
        make_report("PDI-2", donated_on=date(2026, 12, 19)),
        at=AT, actor=ACTOR))
    refused("blank_actor",
            lambda: area.report(make_report("PDI-2"), at=AT, actor=" "))
    refused("pdi_report_not_found", lambda: area.get("PDI-9"))


def test_component_states_from_live_rows(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-STOCK", "DON-1", status="available")
    seed_unit(store, "U-OLD", "DON-1", status="expired")
    seed_unit(store, "U-GONE", "DON-1", status="discarded")
    seed_issue(store, "U-ISSUED", order_id="ORD-1")
    seed_issue(store, "U-TRANSFUSED", order_id="ORD-2")
    store.execute(
        "INSERT INTO recipients (recipient_ref, blood_group, registered_at,"
        " registered_by) VALUES ('PAT-1', 'O-', ?, ?)",
        (format_datetime(AT), ACTOR))
    store.execute(
        "INSERT INTO transfusions (transfusion_id, unit_id, recipient_ref,"
        " hospital_id, order_id, issue_id, allocation_id, transfused_at,"
        " outcome, volume_ml, recorded_by) VALUES ('TX-1', 'U-TRANSFUSED',"
        " 'PAT-1', 'H-1', 'ORD-2', 'ISS-U-TRANSFUSED', 'AL-U-TRANSFUSED',"
        " ?, 'completed', 280, ?)", (format_datetime(AT), ACTOR))
    states = {item.unit_id: (item.state, item.hospital_id)
              for item in area.components("DON-1")}
    assert states == {
        "U-STOCK": (pd.ComponentState.IN_STOCK, ""),
        "U-OLD": (pd.ComponentState.EXPIRED, ""),
        "U-GONE": (pd.ComponentState.DISCARDED, ""),
        "U-ISSUED": (pd.ComponentState.ISSUED, "H-1"),
        "U-TRANSFUSED": (pd.ComponentState.TRANSFUSED, "H-1")}
    area.report(make_report(), at=AT, actor=ACTOR)
    judged = area.assess("PDI-1")
    assert judged.triggered and judged.has_transfused
    assert judged.count(pd.Disposition.QUARANTINE) == 1
    assert judged.count(pd.Disposition.HOSPITAL_RECALL_NOTICE) == 1
    assert judged.count(pd.Disposition.RECIPIENT_LOOKBACK_REFERRAL) == 1
    assert judged.count(pd.Disposition.NO_ACTION) == 2


def unit_status(store: Store, unit_id: str) -> str:
    row = store.query_one(
        "SELECT status FROM component_units WHERE unit_id = ?", (unit_id,))
    assert row is not None
    return str(row["status"])


def test_action_quarantines_stock_and_records_notices(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-STOCK", "DON-1", status="available")
    seed_unit(store, "U-HELD", "DON-1", status="quarantined")
    seed_unit(store, "U-OLD", "DON-1", status="expired")
    seed_issue(store, "U-ISSUED", order_id="ORD-1")
    area.report(make_report(), at=AT, actor=ACTOR)
    refused("invalid_pdi_transition",
            lambda: area.action("PDI-1", at=AT, actor=ACTOR))
    triaged = area.triage("PDI-1", at=AT, actor=ACTOR)
    assert triaged.status is pd.CaseStatus.TRIAGED
    judged = area.action("PDI-1", at=AT, actor=ACTOR)
    assert judged.count(pd.Disposition.QUARANTINE) == 2
    assert unit_status(store, "U-STOCK") == "quarantined"
    assert unit_status(store, "U-HELD") == "quarantined"
    assert unit_status(store, "U-ISSUED") == "issued"
    actions = area.actions("PDI-1")
    assert [(item.unit_id, item.disposition) for item in actions] == [
        ("U-HELD", pd.Disposition.QUARANTINE),
        ("U-ISSUED", pd.Disposition.HOSPITAL_RECALL_NOTICE),
        ("U-OLD", pd.Disposition.NO_ACTION),
        ("U-STOCK", pd.Disposition.QUARANTINE)]
    assert actions[1].hospital_id == "H-1"
    assert area.get("PDI-1").status is pd.CaseStatus.ACTIONED
    refused("invalid_pdi_transition",
            lambda: area.action("PDI-1", at=AT, actor=ACTOR))
    closed = area.close("PDI-1", at=AT, actor=ACTOR)
    assert closed.status is pd.CaseStatus.CLOSED
    actions_audit = audit_values(store, "action")
    assert "unit.quarantine" in actions_audit
    assert actions_audit[-1] == "post_donation.closed"


def test_action_releases_reservation(store: Store) -> None:
    area = seeded(store)
    make_hospital(store, "H-1")
    seed_unit(store, "U-RES", "DON-1", status="reserved")
    store.execute(
        "INSERT INTO hospital_orders (order_id, hospital_id, status, urgency,"
        " placed_at, required_by, placed_by) VALUES ('ORD-1', 'H-1',"
        " 'open', 'routine', ?, ?, ?)",
        (format_datetime(AT), format_datetime(AT), ACTOR))
    store.execute(
        "INSERT INTO order_lines (line_id, order_id, component_type,"
        " patient_group, patient_ref, quantity, required_by) VALUES"
        " ('ORD-1-L1', 'ORD-1', 'red_cells', 'O-', 'PAT-1', 1, ?)",
        (format_datetime(AT),))
    allocation_id = seed_allocation(
        store, "U-RES", line_id="ORD-1-L1", order_id="ORD-1", status="reserved")
    area.report(make_report(), at=AT, actor=ACTOR)
    area.triage("PDI-1", at=AT, actor=ACTOR)
    area.action("PDI-1", at=AT, actor=ACTOR)
    assert unit_status(store, "U-RES") == "quarantined"
    row = store.query_one(
        "SELECT status, release_reason FROM allocations WHERE allocation_id = ?",
        (allocation_id,))
    assert row is not None and row["status"] == "released"
    assert "post-donation" in str(row["release_reason"])


def test_action_outside_window_touches_nothing(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-STOCK", "DON-1", status="available")
    area.report(make_report(onset_on=date(2027, 2, 1),
                            reported_at=datetime(2027, 2, 2, 9, 0,
                                                 tzinfo=timezone.utc)),
                at=datetime(2027, 2, 2, 9, 0, tzinfo=timezone.utc), actor=ACTOR)
    area.triage("PDI-1", at=datetime(2027, 2, 2, 10, 0, tzinfo=timezone.utc),
                actor=ACTOR)
    judged = area.action(
        "PDI-1", at=datetime(2027, 2, 2, 11, 0, tzinfo=timezone.utc),
        actor=ACTOR)
    assert not judged.triggered and not judged.needs_action
    assert unit_status(store, "U-STOCK") == "available"
    assert area.actions("PDI-1")[0].reason == "outside_risk_window"


def actioned_case(store: Store) -> PostDonationStore:
    area = seeded(store)
    seed_unit(store, "U-STOCK", "DON-1", status="available")
    area.report(make_report(), at=AT, actor=ACTOR)
    area.triage("PDI-1", at=AT, actor=ACTOR)
    area.action("PDI-1", at=AT, actor=ACTOR)
    return area


def make_notification(**changes: object) -> pd.DonorNotification:
    values: dict[str, object] = {
        "notification_id": "N-1", "report_id": "PDI-1", "donor_id": "D-1",
        "template": pd.LetterTemplate.DEFERRAL,
        "channel": pd.NotificationChannel.LETTER,
        "dispatched_on": date(2026, 12, 24)}
    values.update(changes)
    return pd.DonorNotification(**values)  # type: ignore[arg-type]


def test_notify_records_dispatch(store: Store) -> None:
    area = actioned_case(store)
    sent = area.notify(make_notification(), at=AT, actor=ACTOR)
    assert sent.actor == ACTOR
    assert area.notifications("PDI-1") == (sent,)
    refused("duplicate_pdi_notification",
            lambda: area.notify(make_notification(), at=AT, actor=ACTOR))
    refused("pdi_notification_template_mismatch", lambda: area.notify(
        make_notification(notification_id="N-2",
                          template=pd.LetterTemplate.THANK_YOU_NO_ACTION),
        at=AT, actor=ACTOR))
    assert audit_values(store, "action")[-1] == "post_donation.notified"


def test_notify_before_action_refused(store: Store) -> None:
    area = seeded(store)
    area.report(make_report(), at=AT, actor=ACTOR)
    refused("pdi_notify_before_action",
            lambda: area.notify(make_notification(), at=AT, actor=ACTOR))
    area.triage("PDI-1", at=AT, actor=ACTOR)
    refused("pdi_notify_before_action",
            lambda: area.notify(make_notification(), at=AT, actor=ACTOR))


def test_standing_summary_and_overdue(store: Store) -> None:
    area = actioned_case(store)
    area.notify(make_notification(), at=AT, actor=ACTOR)
    standing = area.standing("PDI-1", as_of=AT)
    assert standing.report.status is pd.CaseStatus.ACTIONED
    assert standing.assessment.triggered and not standing.sla.breached
    assert len(standing.actions) == 1 and len(standing.notifications) == 1
    summary = area.summary(as_of=AT)
    assert (summary.total, summary.actioned, summary.closed) == (1, 1, 0)
    assert summary.triggered_open == 1 and summary.sla_breached == 0
    assert summary.quarantined == 1 and summary.notifications_sent == 1
    assert summary.hospital_notices == 0 and summary.lookback_referrals == 0
    assert area.overdue(as_of=AT) == ()
    # A second case reported Friday and left received breaches triage
    # once Monday (one working day) has passed.
    friday = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
    area.report(make_report("PDI-2", reported_at=friday,
                            onset_on=date(2026, 12, 24)),
                at=friday, actor=ACTOR)
    monday = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
    assert area.overdue(as_of=monday) == ()
    tuesday = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)
    assert [item.report_id for item in area.overdue(as_of=tuesday)] == ["PDI-2"]
    late = area.summary(as_of=tuesday)
    assert (late.total, late.received, late.sla_breached) == (2, 1, 1)


def test_action_reserved_without_allocation_row(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-RES", "DON-1", status="reserved")
    area.report(make_report(), at=AT, actor=ACTOR)
    area.triage("PDI-1", at=AT, actor=ACTOR)
    area.action("PDI-1", at=AT, actor=ACTOR)
    assert unit_status(store, "U-RES") == "quarantined"
