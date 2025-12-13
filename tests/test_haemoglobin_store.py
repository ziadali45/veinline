"""Haemoglobin store: audited records, screenings, latest pattern."""

from datetime import date
from fractions import Fraction

from conftest import ACTOR, TODAY, make_donor, refused, seed_donation, seed_unit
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
                            Fraction("2.5"), Fraction("0.5"), Fraction(peak), recorded_by=ACTOR)


def add_recorded(store: Store, donor_id: str, variant: hb.HbVariant,
                 peak: str) -> None:
    store.add_donor(make_donor(donor_id), actor=ACTOR, today=TODAY)
    HaemoglobinStore(store).record_variant(
        hb.VariantRecord(f"HB-{donor_id}", donor_id, variant, TODAY,
                         hb.ConfirmationMethod.HPLC, indices(),
                         Fraction("2.5"), Fraction("0.5"), Fraction(peak),
                         recorded_by=ACTOR), actor=ACTOR, today=TODAY)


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


def test_summary_untested_then_trait(store_with_donor: Store) -> None:
    store = HaemoglobinStore(store_with_donor)
    empty = store.summary("D-1")
    assert empty.variant is None and empty.eligibility is None
    assert not empty.neonatal_label.allowed
    assert empty.neonatal_label.sickle_negative is None
    store.record_variant(record(), actor=ACTOR, today=TODAY)
    summary = store.summary("D-1")
    assert summary.variant is hb.HbVariant.AS and summary.action_needed
    assert summary.eligibility is not None and summary.eligibility.eligible
    assert summary.general_label.allowed and not summary.exchange_label.allowed
    assert summary.record_count == 1 and summary.screening_count == 0


def test_prevalence_summary_exact(store: Store) -> None:
    haemoglobin = HaemoglobinStore(store)
    assert haemoglobin.prevalence_summary().screened_donors == 0
    assert haemoglobin.prevalence_summary().carrier_rate is None
    for donor_id, variant, peak in (("D-1", hb.HbVariant.AA, "0"),
                                    ("D-2", hb.HbVariant.AS, "39"),
                                    ("D-3", hb.HbVariant.AS, "38")):
        add_recorded(store, donor_id, variant, peak)
    # A screened-but-unrecorded donor widens the denominator only.
    store.add_donor(make_donor("D-4"), actor=ACTOR, today=TODAY)
    haemoglobin.screen_donor("SCR-9", "D-4", indices(mcv="90"), actor=ACTOR,
                             screened_on=TODAY)
    summary = haemoglobin.prevalence_summary()
    assert summary.screened_donors == 4 and summary.recorded_donors == 3
    sickle = next(rate for rate in summary.rates
                  if rate.variant is hb.HbVariant.AS)
    assert sickle.rate == Fraction(1, 2) and sickle.percent == Fraction(50)
    assert summary.carrier_rate == Fraction(1, 2)


def test_sickle_negative_units_latest_pattern_only(store: Store) -> None:
    haemoglobin = HaemoglobinStore(store)
    for donor_id, variant, peak in (("D-1", hb.HbVariant.AA, "0"),
                                    ("D-2", hb.HbVariant.AC, "38")):
        add_recorded(store, donor_id, variant, peak)
        seed_donation(store, f"DON-{donor_id}", donor_id=donor_id)
        seed_unit(store, f"U-{donor_id}", f"DON-{donor_id}", status="available")
    seed_donation(store, "DON-D-3", donor_id="D-3")  # untested donor
    seed_unit(store, "U-D-3", "DON-D-3", status="available")
    seed_unit(store, "U-QUAR", "DON-D-1", status="quarantined")
    units = haemoglobin.sickle_negative_units()
    assert [unit.unit_id for unit in units] == ["U-D-1"]
    assert units[0].label_text == "sickle-negative (HbAA confirmed)"
    # Correction to AS removes the unit from the listing at once.
    haemoglobin.record_variant(
        hb.VariantRecord("HB-D-1B", "D-1", hb.HbVariant.AS, TODAY,
                         hb.ConfirmationMethod.GLOBIN_GENOTYPE, indices(),
                         Fraction("2.5"), Fraction("0.5"), Fraction(39), recorded_by=ACTOR),
        actor=ACTOR, today=TODAY)
    assert haemoglobin.sickle_negative_units() == ()


def test_summary_ineligible_disease_donor(store_with_donor: Store) -> None:
    store = HaemoglobinStore(store_with_donor)
    store.record_variant(record("HB-9", hb.HbVariant.SS, "92"),
                         actor=ACTOR, today=TODAY)
    summary = store.summary("D-1")
    assert summary.eligibility is not None and not summary.eligibility.eligible
    assert summary.action_needed and not summary.general_label.allowed
