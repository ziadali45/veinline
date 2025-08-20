"""Haemoglobin store: audited records, screenings, latest pattern."""

from datetime import date
from fractions import Fraction

from conftest import ACTOR, TODAY, refused
from veinline import haemoglobin as hb
from veinline.haemoglobin_store import HaemoglobinStore
from veinline.store import Store


def indices(mcv: str = "72", rbc: str = "6") -> hb.RedCellIndices:
    return hb.RedCellIndices(Fraction(mcv), Fraction(22), Fraction(33),
                             Fraction(rbc), Fraction("13.2"), Fraction("43.2"))


def record(record_id: str = "HB-1", variant: hb.HbVariant = hb.HbVariant.AS,
           peak: str = "39", on: date = date(2026, 12, 20)) -> hb.VariantRecord:
    return hb.VariantRecord(record_id, "D-1", variant, on,
                            hb.ConfirmationMethod.SECOND_SAMPLE_HPLC, indices(),
                            Fraction("2.5"), Fraction("0.5"), Fraction(peak), ACTOR)


def test_record_round_trip_exact_and_audited(store_with_donor: Store) -> None:
    store = HaemoglobinStore(store_with_donor)
    stored = store.record_variant(record(), actor=ACTOR, today=TODAY)
    assert stored.indices.mcv_fl == Fraction(72)
    fetched = store.get_record("HB-1")
    assert fetched == stored  # nested indices survive storage exactly
    assert fetched.mentzer_index == Fraction(12)
    trail = store_with_donor.audit_trail("haemoglobin_variant", "HB-1")
    assert len(trail) == 1 and trail[0]["actor"] == ACTOR
    assert "HbAS" in trail[0]["detail"]
    refused("duplicate_haemoglobin_record", lambda: store.record_variant(
        record(), actor=ACTOR, today=TODAY))
    refused("haemoglobin_record_not_found", lambda: store.get_record("HB-404"))
    refused("blank_actor", lambda: store.record_variant(
        record("HB-2"), actor=" ", today=TODAY))


def test_latest_pattern_supersedes_older(store_with_donor: Store) -> None:
    store = HaemoglobinStore(store_with_donor)
    assert store.latest("D-1") is None
    store.record_variant(record(), actor=ACTOR, today=TODAY)
    # Correction: genotype overturns the HPLC suggestion to HbAC.
    store.record_variant(record("HB-2", hb.HbVariant.AC, "38", date(2026, 12, 23)),
                         actor=ACTOR, today=TODAY)
    latest = store.latest("D-1")
    assert latest is not None and latest.variant is hb.HbVariant.AC
    assert [item.record_id for item in store.history("D-1")] == ["HB-1", "HB-2"]
    refused("donor_not_found", lambda: store.latest("D-404"))


def test_screening_recorded_and_confirmed_short_circuits(
        store_with_donor: Store) -> None:
    store = HaemoglobinStore(store_with_donor)
    first = store.screen_donor("SCR-1", "D-1", indices(), actor=ACTOR,
                               screened_on=TODAY)
    assert first.step is hb.ScreeningStep.HPLC_REQUIRED
    assert first.mentzer_index == Fraction(12) and first.action_needed
    assert first.next_tests == ("hplc",)
    store.record_variant(record(), actor=ACTOR, today=TODAY)
    second = store.screen_donor("SCR-2", "D-1", indices(), actor=ACTOR,
                                screened_on=TODAY)
    assert second.step is hb.ScreeningStep.CONFIRMED
    assert second.suggested_variant is hb.HbVariant.AS
    fresh = store.screen_donor("SCR-3", "D-1", indices(), actor=ACTOR,
                               screened_on=TODAY, use_confirmed=False,
                               hplc=hb.HplcFractions(Fraction(58), Fraction("2.5"),
                                                     Fraction("0.5"), Fraction(39)))
    assert fresh.step is hb.ScreeningStep.CONFIRMATION_REQUIRED
    assert [item.screening_id for item in store.screenings("D-1")] == \
        ["SCR-1", "SCR-2", "SCR-3"]
    trail = store_with_donor.audit_trail("haemoglobin_screening", "SCR-1")
    assert len(trail) == 1 and "hplc_required" in trail[0]["detail"]
    refused("duplicate_haemoglobin_screening", lambda: store.screen_donor(
        "SCR-1", "D-1", indices(), actor=ACTOR, screened_on=TODAY))
