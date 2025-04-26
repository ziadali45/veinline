"""Ferritin persistence: actor, audit, duplicates, donor checks."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from veinline import ferritin as fe
from veinline.ferritin_store import FerritinStore
from veinline.store import Store


def result(result_id: str = "FER-1", value: str = "12.5",
           on: date = date(2026, 12, 20), donor_id: str = "D-1") -> fe.FerritinResult:
    return fe.FerritinResult(result_id, donor_id, Fraction(value), on, "immunoassay", "")


def advice(advice_id: str = "ADV-1", based_on: str | None = "FER-1") -> fe.IronSupplementAdvice:
    return fe.IronSupplementAdvice(advice_id, "D-1", TODAY,
                                   fe.SupplementPreparation.FERROUS_SULFATE, 65, 7, 90, "",
                                   based_on_result_id=based_on)


@pytest.fixture()
def ferritin(store_with_donor: Store) -> FerritinStore:
    return FerritinStore(store_with_donor)


def test_record_result_round_trips_exact_fraction(ferritin: FerritinStore) -> None:
    stored = ferritin.record_result(result(), actor=ACTOR, today=TODAY)
    assert stored.recorded_by == ACTOR
    assert ferritin.get_result("FER-1").ferritin_ng_ml == Fraction(25, 2)
    refused("duplicate_ferritin_result",
            lambda: ferritin.record_result(result(), actor=ACTOR, today=TODAY))
    refused("donor_not_found", lambda: ferritin.record_result(
        result("FER-2", donor_id="D-404"), actor=ACTOR, today=TODAY))
    refused("blank_actor", lambda: ferritin.record_result(
        result("FER-3"), actor=" ", today=TODAY))
    refused("ferritin_result_not_found", lambda: ferritin.get_result("FER-404"))


def test_history_is_assay_ordered_and_latest_is_newest(ferritin: FerritinStore) -> None:
    ferritin.record_result(result("FER-2", "45", date(2026, 11, 20)), actor=ACTOR, today=TODAY)
    ferritin.record_result(result("FER-1", "60", date(2026, 10, 21)), actor=ACTOR, today=TODAY)
    ferritin.record_result(result("FER-3", "30", date(2026, 12, 20)), actor=ACTOR, today=TODAY)
    assert [r.result_id for r in ferritin.history("D-1")] == ["FER-1", "FER-2", "FER-3"]
    latest = ferritin.latest_result("D-1")
    assert latest is not None and latest.result_id == "FER-3"
    assert [r.result_id for r in ferritin.history("D-1", limit=1, offset=1)] == ["FER-2"]


def test_record_advice_checks_result_ownership(ferritin: FerritinStore,
                                              store_with_donor: Store) -> None:
    ferritin.record_result(result(), actor=ACTOR, today=TODAY)
    stored = ferritin.record_advice(advice(), actor=ACTOR, today=TODAY)
    assert stored.advised_by == ACTOR and stored.ends_on == date(2027, 3, 23)
    assert [a.advice_id for a in ferritin.list_advice("D-1")] == ["ADV-1"]
    refused("duplicate_iron_advice",
            lambda: ferritin.record_advice(advice(), actor=ACTOR, today=TODAY))
    refused("ferritin_result_not_found", lambda: ferritin.record_advice(
        advice("ADV-2", based_on="FER-404"), actor=ACTOR, today=TODAY))
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    mismatched = fe.IronSupplementAdvice(
        "ADV-3", "D-2", TODAY, fe.SupplementPreparation.FERROUS_SULFATE, 65, 7, 90, "",
        based_on_result_id="FER-1")
    refused("advice_result_donor_mismatch",
            lambda: ferritin.record_advice(mismatched, actor=ACTOR, today=TODAY))


def test_writes_are_audited(ferritin: FerritinStore, store_with_donor: Store) -> None:
    ferritin.record_result(result(), actor=ACTOR, today=TODAY)
    ferritin.record_advice(advice(), actor=ACTOR, today=TODAY)
    rows = store_with_donor.query(
        "SELECT action, entity_type, entity_id, actor FROM audit_log"
        " WHERE action LIKE '%ferritin%' OR action LIKE '%iron%' ORDER BY audit_id")
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("ferritin_result.record", "ferritin_result", "FER-1", ACTOR),
        ("iron_supplement_advice.record", "iron_supplement_advice", "ADV-1", ACTOR)]
    detail = store_with_donor.scalar(
        "SELECT detail FROM audit_log WHERE entity_id = 'FER-1'")
    assert "25/2 ng/mL (deficient)" in str(detail)
