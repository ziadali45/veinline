"""Post-donation persistence: intake checks and component states."""

from __future__ import annotations

from datetime import date, datetime, timezone

from conftest import ACTOR, audit_values, refused, seed_donation, seed_unit
from haemovigilance_helpers import seed_issue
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
