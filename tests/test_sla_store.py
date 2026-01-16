"""Store: SLA definition guards, audit, listing."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from billing_helpers import issue_emergency_units, make_contract, make_price_list
from conftest import ACTOR, refused
from order_helpers import make_hospital, order_line, place_order
from sla_helpers import make_definition, seed_sla
from veinline.billing import ContractStatus
from veinline.order_store import OrderStore
from veinline.orders import Urgency
from veinline.sla import MonthlyScorecard, SlaMeasurement, SlaStatus
from veinline.sla_store import SlaStore
from veinline.store import Store


def test_define_round_trip_audit_and_listing(store: Store) -> None:
    created = seed_sla(store)
    assert created.actor == ACTOR
    assert created.fill_rate_target == Fraction(19, 20)
    assert SlaStore(store).get_definition("SLA-1") == created
    assert [item.sla_id for item in SlaStore(store).list_definitions(
        hospital_id="H-1")] == ["SLA-1"]
    assert SlaStore(store).list_definitions(hospital_id="H-404") == ()
    assert audit_actions(store, "SLA-1") == ["sla.define"]
    refused("duplicate_sla", lambda: SlaStore(store).define(
        make_definition(effective_from=date(2027, 1, 1),
                        effective_to=date(2027, 1, 31)), actor=ACTOR))
    refused("sla_overlap", lambda: SlaStore(store).define(
        make_definition(sla_id="SLA-2"), actor=ACTOR))
    refused("sla_not_found", lambda: SlaStore(store).get_definition("SLA-404"))
    refused("blank_actor", lambda: SlaStore(store).define(
        make_definition(sla_id="SLA-3", effective_from=date(2027, 2, 1),
                        effective_to=date(2027, 2, 28)), actor=" "))


def _two_hospitals_and_tariff(store: Store) -> None:
    make_hospital(store)
    make_hospital(store, "H-2")
    make_price_list(store)


def test_define_contract_guards(store: Store) -> None:
    _two_hospitals_and_tariff(store)
    make_contract(store, status=ContractStatus.DRAFT)
    refused("sla_contract_not_active", lambda: SlaStore(store).define(
        make_definition(), actor=ACTOR))
    refused("hospital_not_found", lambda: SlaStore(store).define(
        make_definition(hospital_id="H-404"), actor=ACTOR))
    refused("contract_not_found", lambda: SlaStore(store).define(
        make_definition(contract_id="CON-404"), actor=ACTOR))


def test_define_mismatch_and_outside_contract(store: Store) -> None:
    _two_hospitals_and_tariff(store)
    make_contract(store, ends_on=date(2026, 12, 31))
    refused("sla_contract_hospital_mismatch", lambda: SlaStore(store).define(
        make_definition(hospital_id="H-2"), actor=ACTOR))
    refused("sla_outside_contract", lambda: SlaStore(store).define(
        make_definition(effective_to=date(2027, 1, 31)), actor=ACTOR))
    refused("sla_outside_contract", lambda: SlaStore(store).define(
        replace(make_definition(), effective_to=None), actor=ACTOR))
    created = SlaStore(store).define(make_definition(), actor=ACTOR)
    assert created.effective_to == date(2026, 12, 31)
    make_contract(store, "CON-2", hospital_id="H-2", starts_on=date(2026, 12, 15),
                  ends_on=date(2026, 12, 31))
    refused("sla_outside_contract", lambda: SlaStore(store).define(
        make_definition(sla_id="SLA-2", hospital_id="H-2", contract_id="CON-2"),
        actor=ACTOR))


MEASURED_AT = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)


def place_emergency_order(store: Store) -> None:
    place_order(store, (order_line(quantity=2),), urgency=Urgency.EMERGENCY)


def audit_actions(store: Store, entity_id: str) -> list[str]:
    return [str(row["action"]) for row in store.audit_trail("sla", entity_id)]


def december_card(store: Store) -> MonthlyScorecard:
    return SlaStore(store).scorecard("H-1", date(2026, 12, 1), date(2026, 12, 31))


def measure_december(store: Store, measurement_id: str = "M-1") -> SlaMeasurement:
    return SlaStore(store).measure(
        measurement_id, "SLA-1", date(2026, 12, 1), date(2026, 12, 31),
        MEASURED_AT, actor=ACTOR)


def test_measure_compliant_from_real_issue(store: Store) -> None:
    seed_sla(store)
    issue_emergency_units(store, quantity=2)
    compliant_record = measure_december(store)
    assert compliant_record.status is SlaStatus.COMPLIANT
    assert compliant_record.breach_codes == ()
    assert compliant_record.fill_rate == Fraction(1)
    assert compliant_record.on_time_rate == Fraction(1)
    assert compliant_record.orders_count == 1 and compliant_record.credit_minor == 0
    rows = SlaStore(store).urgency_rows("M-1")
    emergency = next(row for row in rows if row.urgency is Urgency.EMERGENCY)
    assert emergency.mean_delivery_minutes == Fraction(120)
    assert SlaStore(store).get_measurement("M-1") == compliant_record
    assert [item.measurement_id for item in SlaStore(store).list_measurements(
        hospital_id="H-1")] == ["M-1"]
    assert audit_actions(store, "M-1") == ["sla.measured"]
    refused("duplicate_sla_measurement_period", lambda: SlaStore(store).measure(
        "M-2", "SLA-1", date(2026, 12, 1), date(2026, 12, 31), MEASURED_AT, actor=ACTOR))


def test_measure_breached_unfilled_emergency(store: Store) -> None:
    seed_sla(store)
    place_emergency_order(store)
    place_order(store, (order_line("ORD-2-L1", order_id="ORD-2", quantity=4),),
                order_id="ORD-2", urgency=Urgency.ROUTINE)
    OrderStore(store).cancel_order("ORD-2", actor=ACTOR, reason="no longer needed",
                                   at=MEASURED_AT)
    breached_record = measure_december(store)
    assert breached_record.status is SlaStatus.BREACHED
    assert breached_record.breach_codes == ("fill_rate_breach", "on_time_breach",
                                   "emergency_delivery_breach")
    assert breached_record.orders_count == 1 and breached_record.required_units == 2
    assert breached_record.fill_rate == Fraction(0) and breached_record.credit_minor == 20000
    assert audit_actions(store, "M-1") == ["sla.breached"]


def test_measure_refusals(store: Store) -> None:
    seed_sla(store)
    refused("sla_measurement_period_open", lambda: SlaStore(store).measure(
        "M-1", "SLA-1", date(2026, 12, 1), date(2026, 12, 31),
        datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc), actor=ACTOR))
    refused("sla_period_outside_definition", lambda: SlaStore(store).measure(
        "M-1", "SLA-1", date(2026, 11, 1), date(2026, 11, 30), MEASURED_AT, actor=ACTOR))
    refused("sla_not_found", lambda: SlaStore(store).measure(
        "M-1", "SLA-404", date(2026, 12, 1), date(2026, 12, 31), MEASURED_AT, actor=ACTOR))
    refused("sla_measurement_not_found",
            lambda: SlaStore(store).get_measurement("M-404"))
    quiet_record = measure_december(store)
    assert quiet_record.status is SlaStatus.NO_ACTIVITY and quiet_record.fill_rate is None


def test_scorecard_measured_missing_and_partial(store: Store) -> None:
    seed_sla(store)
    missing_card = december_card(store)
    assert missing_card.missing_count == 1 and missing_card.needs_attention
    assert missing_card.entries[0].reason_codes == ("measurement_missing",)
    issue_emergency_units(store, quantity=2)
    measure_december(store)
    compliant_card = december_card(store)
    assert compliant_card.compliant_count == 1
    assert not compliant_card.needs_attention
    assert compliant_card.entries[0].measurement_id == "M-1"
    empty = SlaStore(store).scorecard("H-1", date(2027, 2, 1), date(2027, 2, 28))
    assert empty.entries == () and not empty.needs_attention
    refused("bad_month_period", lambda: SlaStore(store).scorecard(
        "H-1", date(2026, 12, 2), date(2026, 12, 31)))
    refused("hospital_not_found", lambda: SlaStore(store).scorecard(
        "H-404", date(2026, 12, 1), date(2026, 12, 31)))


def test_scorecard_credit_delta_vs_previous_month(store: Store) -> None:
    make_hospital(store)
    make_price_list(store)
    make_contract(store, starts_on=date(2026, 11, 1))
    SlaStore(store).define(make_definition(effective_from=date(2026, 11, 1)),
                           actor=ACTOR)
    place_emergency_order(store)
    measure_december(store)
    unmeasured = december_card(store)
    assert unmeasured.previous_credit_minor is None
    assert unmeasured.credit_delta_minor is None
    SlaStore(store).measure("M-NOV", "SLA-1", date(2026, 11, 1), date(2026, 11, 30),
                            datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc),
                            actor=ACTOR)
    delta_card = december_card(store)
    assert delta_card.previous_credit_minor == 0
    assert delta_card.total_credit_minor == 20000
    assert delta_card.credit_delta_minor == 20000
    november = SlaStore(store).scorecard("H-1", date(2026, 11, 1), date(2026, 11, 30))
    assert november.previous_credit_minor is None
    assert november.credit_delta_minor is None


def test_at_risk_from_real_open_orders(store: Store) -> None:
    seed_sla(store, sla_id="SLA-1")
    place_emergency_order(store)
    at = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    definition, chase = SlaStore(store).at_risk("H-1", at, within_minutes=1440)
    assert definition.sla_id == "SLA-1"
    assert [item.order_id for item in chase] == ["ORD-1"]
    assert chase[0].minutes_to_deadline == 60 and not chase[0].overdue
    assert chase[0].remaining_units == 2
    _, overdue = SlaStore(store).at_risk(
        "H-1", datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc), within_minutes=0)
    assert overdue[0].overdue and overdue[0].minutes_to_deadline == -60
    refused("sla_not_in_force", lambda: SlaStore(store).at_risk(
        "H-1", datetime(2027, 2, 1, tzinfo=timezone.utc), within_minutes=60))
    refused("hospital_not_found", lambda: SlaStore(store).at_risk(
        "H-404", at, within_minutes=60))

