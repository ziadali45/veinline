"""Bacterial screening domain: timing, classification, shelf, rates."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline import bacterial as bac

COLLECTED = datetime(2027, 1, 10, 9, 0, tzinfo=timezone.utc)


def sample(**overrides: object) -> bac.ScreeningSample:
    base = bac.ScreeningSample(
        sample_id="BS-1", unit_id="PLT-1", donation_id="DON-1",
        unit_kind=bac.UnitKind.APHERESIS, collected_at=COLLECTED,
        sampled_at=COLLECTED + timedelta(hours=30),
        inoculated_at=COLLECTED + timedelta(hours=31),
        aerobic_volume_ml=9, anaerobic_volume_ml=9)
    return replace(base, **overrides)  # type: ignore[arg-type]


def event(kind: bac.EventKind, hours: float, **overrides: object) -> bac.CultureEvent:
    base = bac.CultureEvent(
        event_id=f"EV-{kind.value}-{hours}", sample_id="BS-1", kind=kind,
        bottle=bac.Bottle.NONE,
        occurred_at=COLLECTED + timedelta(hours=31 + hours))
    return replace(base, **overrides)  # type: ignore[arg-type]


def positive(organism: str = "staphylococcus_epidermidis",
             bottle: bac.Bottle = bac.Bottle.AEROBIC) -> tuple[bac.CultureEvent, ...]:
    return (event(bac.EventKind.POSITIVE_SIGNAL, 18, bottle=bottle),
            event(bac.EventKind.GRAM_STAIN, 19, gram_result="gram_positive_cocci"),
            event(bac.EventKind.ORGANISM_IDENTIFIED, 40, organism=organism))


def siblings() -> tuple[bac.SiblingUnit, ...]:
    states = [(bac.SiblingState.IN_STOCK, ""), (bac.SiblingState.ISSUED, "H-1"),
              (bac.SiblingState.TRANSFUSED, "H-1"), (bac.SiblingState.DISCARDED, ""),
              (bac.SiblingState.EXPIRED, "")]
    return tuple(bac.SiblingUnit(sample_id="BS-1", unit_id=f"SIB-{index}",
                                 donation_id="DON-1", state=state, hospital_id=hospital)
                 for index, (state, hospital) in enumerate(states))


def test_sample_validation_and_timing_rules() -> None:
    checked = bac.validate_sample(sample())
    assert (checked.total_volume_ml, checked.bottles) == (18, bac.Bottle.BOTH)
    assert checked.sample_delay_hours == Fraction(31)
    assert bac.validate_sample(sample(anaerobic_volume_ml=0)).bottles is bac.Bottle.AEROBIC
    refused("bacterial_sample_too_early", lambda: bac.validate_sample(sample(
        sampled_at=COLLECTED + timedelta(hours=20),
        inoculated_at=COLLECTED + timedelta(hours=23, minutes=59))))
    # Exactly 24 hours post collection is the first lawful inoculation.
    bac.validate_sample(sample(sampled_at=COLLECTED + timedelta(hours=24),
                               inoculated_at=COLLECTED + timedelta(hours=24)))
    refused("bacterial_sample_order", lambda: bac.validate_sample(
        sample(sampled_at=COLLECTED)))
    refused("bacterial_bottle_volume_out_of_range",
            lambda: bac.validate_sample(sample(aerobic_volume_ml=3)))
    refused("bacterial_bottle_volume_out_of_range",
            lambda: bac.validate_sample(sample(anaerobic_volume_ml=11)))
    refused("bacterial_incubation_temp_out_of_range",
            lambda: bac.validate_sample(sample(incubation_temp_tenths_c=349)))
    refused("bacterial_patient_organism_without_transfusion",
            lambda: bac.validate_sample(sample(patient_organism="escherichia_coli")))
    refused("unknown_organism", lambda: bac.normalise_organism("mystery bug"))
    assert bac.normalise_organism("Staphylococcus epidermidis") == "staphylococcus_epidermidis"
    assert bac.is_skin_flora("cutibacterium_acnes")
    assert not bac.is_skin_flora("staphylococcus_aureus")


def test_event_and_sibling_validation() -> None:
    refused("bacterial_organism_required", lambda: bac.validate_event(
        event(bac.EventKind.ORGANISM_IDENTIFIED, 40)))
    refused("bacterial_organism_unexpected", lambda: bac.validate_event(
        event(bac.EventKind.POSITIVE_SIGNAL, 5, bottle=bac.Bottle.AEROBIC,
              organism="escherichia_coli")))
    refused("bacterial_gram_required", lambda: bac.validate_event(
        event(bac.EventKind.GRAM_STAIN, 5)))
    refused("bacterial_gram_unexpected", lambda: bac.validate_event(
        event(bac.EventKind.NEGATIVE_TO_DATE, 24, gram_result="yeast")))
    refused("bacterial_bottle_required", lambda: bac.validate_event(
        event(bac.EventKind.POSITIVE_SIGNAL, 5)))
    refused("bacterial_bottle_unexpected", lambda: bac.validate_event(
        event(bac.EventKind.FINAL_NEGATIVE, 120, bottle=bac.Bottle.AEROBIC)))
    refused("bacterial_hospital_required", lambda: bac.validate_sibling(
        replace(siblings()[1], hospital_id="")))
    assert bac.validate_sibling(siblings()[1]).hospital_id == "H-1"


def test_negative_to_date_release_and_seven_day_extension() -> None:
    early = bac.assess(sample(), (), at=COLLECTED + timedelta(hours=40))
    assert early.status is bac.SampleStatus.INCUBATING and not early.releasable
    assert early.reason_codes == ("awaiting_negative_to_date",)
    assert early.unit_disposition is bac.Disposition.QUARANTINE
    due = bac.assess(sample(), (), at=COLLECTED + timedelta(hours=60))
    assert due.reason_codes == ("negative_to_date_due",) and not due.releasable
    judged = bac.assess(sample(), (event(bac.EventKind.NEGATIVE_TO_DATE, 24),),
                        siblings(), at=COLLECTED + timedelta(hours=60))
    assert judged.status is bac.SampleStatus.NEGATIVE_TO_DATE and judged.releasable
    assert judged.classification is bac.Classification.PENDING
    assert judged.incubation_hours == Fraction(29)
    assert judged.shelf.extended and judged.shelf.shelf_days == 7
    assert judged.shelf.expires_at == COLLECTED + timedelta(days=7)
    assert {a.disposition for a in judged.sibling_actions} == {bac.Disposition.NONE}
    final = bac.assess(sample(), (event(bac.EventKind.NEGATIVE_TO_DATE, 24),
                                  event(bac.EventKind.FINAL_NEGATIVE, 120)),
                       at=COLLECTED + timedelta(days=6))
    assert final.status is bac.SampleStatus.FINAL_NEGATIVE and final.releasable
    assert final.classification is bac.Classification.NOT_APPLICABLE
    expired = bac.assess(sample(), (event(bac.EventKind.NEGATIVE_TO_DATE, 24),),
                         at=COLLECTED + timedelta(days=7))
    assert not expired.releasable and "expired" in expired.reason_codes


@pytest.mark.parametrize(("overrides", "reasons"), [
    ({"anaerobic_volume_ml": 0}, ("anaerobic_bottle_missing", "volume_below_large_volume")),
    ({"aerobic_volume_ml": 7, "anaerobic_volume_ml": 9}, ("bottle_volume_below_8ml",)),
    ({"aerobic_volume_ml": 8, "anaerobic_volume_ml": 7},
     ("volume_below_large_volume", "bottle_volume_below_8ml")),
    ({"sampled_at": COLLECTED + timedelta(hours=49),
      "inoculated_at": COLLECTED + timedelta(hours=49)}, ("inoculation_after_48h",)),
])
def test_extension_conditions_each_named(overrides: dict[str, object],
                                         reasons: tuple[str, ...]) -> None:
    shelf = bac.shelf_life(sample(**overrides), (event(bac.EventKind.NEGATIVE_TO_DATE, 60),))
    assert not shelf.extended and shelf.shelf_days == 5
    assert shelf.reason_codes == reasons
    assert shelf.expires_at == COLLECTED + timedelta(days=5)


def test_positive_quarantines_and_recalls_siblings() -> None:
    judged = bac.assess(sample(), positive(), siblings(), at=COLLECTED + timedelta(hours=80))
    assert judged.status is bac.SampleStatus.POSITIVE
    assert judged.classification is bac.Classification.PENDING and not judged.releasable
    assert judged.unit_disposition is bac.Disposition.QUARANTINE
    assert judged.time_to_positivity_hours == Fraction(18)
    assert judged.positive_bottles == ("aerobic",)
    assert [a.disposition for a in judged.sibling_actions] == [
        bac.Disposition.QUARANTINE, bac.Disposition.RECALL_NOTICE,
        bac.Disposition.LOOKBACK_REFERRAL, bac.Disposition.NO_ACTION,
        bac.Disposition.NO_ACTION]
    assert "skin_flora_single_bottle" in judged.reason_codes
    assert "confirmatory_pending" in judged.reason_codes
    assert judged.shelf.reason_codes == ("positive_signal", "negative_to_date_missing")


def test_false_positive_skin_flora_single_bottle_releases() -> None:
    events = (*positive(), event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60))
    judged = bac.assess(sample(), events, siblings(), at=COLLECTED + timedelta(hours=100))
    assert judged.classification is bac.Classification.FALSE_POSITIVE
    assert judged.status is bac.SampleStatus.FALSE_POSITIVE and judged.releasable
    assert judged.unit_disposition is bac.Disposition.RELEASE
    assert judged.shelf.shelf_days == 5  # a signal forfeits the extension
    assert [a.disposition for a in judged.sibling_actions] == [
        bac.Disposition.RELEASE, bac.Disposition.NO_ACTION, bac.Disposition.NO_ACTION,
        bac.Disposition.NO_ACTION, bac.Disposition.NO_ACTION]
    # No organism grown at all plus a quiet repeat is also false.
    quiet = (event(bac.EventKind.POSITIVE_SIGNAL, 10, bottle=bac.Bottle.AEROBIC),
             event(bac.EventKind.GRAM_STAIN, 11, gram_result="no_organisms_seen"),
             event(bac.EventKind.CONFIRMATORY_NEGATIVE, 50))
    assert bac.classify(sample(), quiet) is bac.Classification.FALSE_POSITIVE


def test_true_positive_routes_and_indeterminate() -> None:
    confirmed = (*positive("escherichia_coli"),
                 event(bac.EventKind.CONFIRMATORY_POSITIVE, 60,
                       organism="escherichia_coli"))
    judged = bac.assess(sample(), confirmed, siblings(), at=COLLECTED + timedelta(hours=100))
    assert judged.classification is bac.Classification.TRUE_POSITIVE
    assert judged.status is bac.SampleStatus.CONFIRMED_POSITIVE
    assert judged.unit_disposition is bac.Disposition.DISCARD
    assert judged.sibling_actions[0].disposition is bac.Disposition.DISCARD
    assert "gram_organism_mismatch" in judged.reason_codes  # cocci stain, rod organism
    both = bac.classify(sample(), positive(bottle=bac.Bottle.BOTH))
    assert both is bac.Classification.TRUE_POSITIVE  # skin flora in both bottles is real
    patient = sample(transfused=True, patient_organism="staphylococcus_epidermidis")
    judged = bac.assess(patient, positive(), at=COLLECTED + timedelta(hours=80))
    assert judged.classification is bac.Classification.TRUE_POSITIVE
    assert judged.unit_disposition is bac.Disposition.LOOKBACK_REFERRAL
    assert "patient_organism_match" in judged.reason_codes
    # A non-skin organism in one bottle is not waved away by one quiet repeat,
    # and a patient carrying a different organism blocks the false call too.
    repeat_quiet = (*positive("staphylococcus_aureus"),
                    event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60))
    assert bac.classify(sample(), repeat_quiet) is bac.Classification.INDETERMINATE
    other_patient = sample(transfused=True, patient_organism="escherichia_coli")
    skin_quiet = (*positive(), event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60))
    assert bac.classify(other_patient, skin_quiet) is bac.Classification.FALSE_POSITIVE
    mismatched_repeat = (*positive(), event(bac.EventKind.CONFIRMATORY_POSITIVE, 60,
                                            organism="escherichia_coli"))
    assert bac.classify(sample(), mismatched_repeat) is bac.Classification.PENDING


@pytest.mark.parametrize(("events", "code"), [
    ((event(bac.EventKind.NEGATIVE_TO_DATE, 23),), "bacterial_negative_to_date_too_early"),
    ((event(bac.EventKind.FINAL_NEGATIVE, 119),), "bacterial_final_negative_too_early"),
    ((event(bac.EventKind.GRAM_STAIN, 5, gram_result="yeast"),),
     "bacterial_event_without_positive"),
    ((*positive(), event(bac.EventKind.NEGATIVE_TO_DATE, 50)),
     "bacterial_negative_after_positive"),
    ((*positive(), event(bac.EventKind.FINAL_NEGATIVE, 130)),
     "bacterial_final_after_positive"),
    ((event(bac.EventKind.FINAL_NEGATIVE, 120),
      event(bac.EventKind.NEGATIVE_TO_DATE, 121)), "bacterial_event_after_final"),
    ((event(bac.EventKind.POSITIVE_SIGNAL, 5, bottle=bac.Bottle.AEROBIC),
      event(bac.EventKind.POSITIVE_SIGNAL, 6, bottle=bac.Bottle.AEROBIC)),
     "duplicate_bacterial_positive"),
    ((*positive(), event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60),
      event(bac.EventKind.CONFIRMATORY_POSITIVE, 61, organism="escherichia_coli")),
     "duplicate_bacterial_confirmatory"),
    ((event(bac.EventKind.NEGATIVE_TO_DATE, 24, sample_id="BS-2"),),
     "bacterial_event_sample_mismatch"),
    ((event(bac.EventKind.NEGATIVE_TO_DATE, -1),), "bacterial_event_before_inoculation"),
])
def test_event_sequence_refusals(events: tuple[bac.CultureEvent, ...], code: str) -> None:
    refused(code, lambda: bac.assess(sample(), events, at=COLLECTED + timedelta(days=8)))


def test_sequence_duplicate_and_uninoculated_bottle() -> None:
    twice = event(bac.EventKind.NEGATIVE_TO_DATE, 24)
    refused("duplicate_bacterial_event",
            lambda: bac.classify(sample(), (twice, twice)))
    refused("bacterial_bottle_not_inoculated", lambda: bac.classify(
        sample(anaerobic_volume_ml=0),
        (event(bac.EventKind.POSITIVE_SIGNAL, 5, bottle=bac.Bottle.ANAEROBIC),)))
    refused("bacterial_assessment_before_inoculation",
            lambda: bac.assess(sample(), (), at=COLLECTED))


def test_contamination_rates_are_exact_per_10000() -> None:
    def variant(index: int, events: tuple[bac.CultureEvent, ...]
                ) -> tuple[bac.ScreeningSample, tuple[bac.CultureEvent, ...]]:
        mine = sample(sample_id=f"BS-{index}", unit_id=f"PLT-{index}")
        return mine, tuple(replace(item, sample_id=mine.sample_id,
                                   event_id=f"{item.event_id}-{index}") for item in events)

    screened = (
        variant(1, (*positive("escherichia_coli"),
                    event(bac.EventKind.CONFIRMATORY_POSITIVE, 60,
                          organism="escherichia_coli"))),
        variant(2, (*positive(), event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60))),
        variant(3, positive()),
        variant(4, (event(bac.EventKind.FINAL_NEGATIVE, 120),)),
    )
    summary = bac.contamination_summary(screened)
    assert (summary.screened, summary.initial_positive, summary.true_positive,
            summary.false_positive, summary.pending_positive,
            summary.final_negative) == (4, 3, 1, 1, 1, 1)
    assert summary.initial_rate_per_10000 == Fraction(7500)
    assert summary.true_rate_per_10000 == Fraction(2500)
    assert summary.false_rate_per_10000 == Fraction(2500)
    assert summary.organism_counts == (("staphylococcus_epidermidis", 2),
                                       ("escherichia_coli", 1))
    assert bac.per_10000(1, 3) == Fraction(10000, 3)
    assert bac.per_10000(0, 0) is None
    empty = bac.contamination_summary(())
    assert empty.screened == 0 and empty.true_rate_per_10000 is None
