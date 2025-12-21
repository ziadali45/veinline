"""Iron programme domain: criteria, course validation, schedules."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from conftest import TODAY, refused
from veinline.donors import Sex
from veinline.ferritin import IronStatus, SupplementPreparation
from veinline.iron_program import (
    ProgrammeEnrolment,
    assess_enrolment,
    dispensing_schedule,
    dose_dates,
    dose_offsets,
    validate_enrolment,
)

ENROLLED = date(2026, 12, 24)


def make_enrolment(**changes: object) -> ProgrammeEnrolment:
    fields: dict[str, object] = {
        "enrolment_id": "IP-1", "donor_id": "D-1", "enrolled_on": ENROLLED,
        "baseline_ferritin_ng_ml": Fraction(25), "baseline_status": IronStatus.BORDERLINE,
        "preparation": SupplementPreparation.FERROUS_SULFATE, "elemental_iron_mg": 65,
        "doses_per_week": 3, "duration_days": 60, "tablet_cost_minor": 15,
        "programme_cost_minor": 2500, "actor": "nurse-1",
    }
    fields.update(changes)
    return ProgrammeEnrolment(**fields)  # type: ignore[arg-type]


def test_deficient_and_borderline_donors_enrol_outright() -> None:
    deficient = assess_enrolment(Fraction(12), Sex.FEMALE, donations_last_year=0)
    assert deficient.eligible and deficient.reason_codes == ("ferritin_deficient",)
    assert deficient.plan.doses_per_week == 7 and deficient.plan.duration_days == 90
    borderline = assess_enrolment(Fraction(25), Sex.FEMALE, donations_last_year=1)
    assert borderline.eligible and borderline.reason_codes == ("ferritin_borderline",)
    assert borderline.plan.doses_per_week == 3 and borderline.plan.duration_days == 60


def test_low_adequate_frequent_donor_enrols_others_do_not() -> None:
    # Female adequate from 30; low-adequate is below 50.
    low_frequent = assess_enrolment(Fraction(49), Sex.FEMALE, donations_last_year=3)
    assert low_frequent.eligible
    assert low_frequent.reason_codes == ("low_adequate_frequent_donor",)
    low_infrequent = assess_enrolment(Fraction(49), Sex.FEMALE, donations_last_year=2)
    assert not low_infrequent.eligible
    assert low_infrequent.reason_codes == ("donation_not_frequent",)
    comfortable = assess_enrolment(Fraction(50), Sex.FEMALE, donations_last_year=6)
    assert not comfortable.eligible
    assert comfortable.reason_codes == ("ferritin_adequate_not_low",)
    neither = assess_enrolment(Fraction(80), Sex.FEMALE, donations_last_year=0)
    assert neither.reason_codes == ("ferritin_adequate_not_low", "donation_not_frequent")


def test_high_ferritin_never_enrols_and_bad_inputs_refuse() -> None:
    high = assess_enrolment(Fraction(400), Sex.MALE, donations_last_year=6)
    assert not high.eligible and high.reason_codes == ("ferritin_high_investigate",)
    refused("implausible_ferritin",
            lambda: assess_enrolment(Fraction(0), Sex.FEMALE, donations_last_year=0))
    refused("donations_last_year_out_of_range",
            lambda: assess_enrolment(Fraction(12), Sex.FEMALE, donations_last_year=53))


def test_validate_enrolment_normalises_and_refuses_incoherence() -> None:
    stored = validate_enrolment(make_enrolment(enrolment_id=" IP-1 ", notes=" course "),
                                Sex.FEMALE, donations_last_year=1, today=TODAY)
    assert stored.enrolment_id == "IP-1" and stored.notes == "course"
    assert stored.ends_on == date(2027, 2, 21)
    refused("future_enrolled_on", lambda: validate_enrolment(
        make_enrolment(enrolled_on=date(2026, 12, 25)), Sex.FEMALE,
        donations_last_year=1, today=TODAY))
    refused("baseline_status_mismatch", lambda: validate_enrolment(
        make_enrolment(baseline_status=IronStatus.ADEQUATE), Sex.FEMALE,
        donations_last_year=1, today=TODAY))
    refused("iron_program_not_eligible", lambda: validate_enrolment(
        make_enrolment(baseline_ferritin_ng_ml=Fraction(80),
                       baseline_status=IronStatus.ADEQUATE), Sex.FEMALE,
        donations_last_year=1, today=TODAY))
    refused("preparation_not_iron_salt", lambda: validate_enrolment(
        make_enrolment(preparation=SupplementPreparation.DIETARY_ONLY), Sex.FEMALE,
        donations_last_year=1, today=TODAY))
    refused("doses_per_week_out_of_range", lambda: validate_enrolment(
        make_enrolment(doses_per_week=8), Sex.FEMALE, donations_last_year=1, today=TODAY))
    refused("duration_days_out_of_range", lambda: validate_enrolment(
        make_enrolment(duration_days=27), Sex.FEMALE, donations_last_year=1, today=TODAY))
    refused("tablet_cost_minor_out_of_range", lambda: validate_enrolment(
        make_enrolment(tablet_cost_minor=-1), Sex.FEMALE, donations_last_year=1, today=TODAY))


def test_dose_pattern_spreads_evenly_from_enrolment() -> None:
    assert dose_offsets(7) == (0, 1, 2, 3, 4, 5, 6)
    assert dose_offsets(3) == (0, 2, 4)
    assert dose_offsets(2) == (0, 3)
    assert dose_offsets(1) == (0,)
    refused("doses_per_week_out_of_range", lambda: dose_offsets(0))
    doses = dose_dates(make_enrolment())
    # 60 days at 3/week: eight full weeks (24) plus offsets 0, 2 of week nine.
    assert len(doses) == 26
    assert doses[:4] == (date(2026, 12, 24), date(2026, 12, 26),
                         date(2026, 12, 28), date(2026, 12, 31))
    assert doses[-1] == date(2027, 2, 20)


def test_dispensing_schedule_is_exact_28_day_packs() -> None:
    enrolment = make_enrolment()
    slots = dispensing_schedule(enrolment)
    assert [(slot.due_on, slot.tablets, slot.cumulative_tablets) for slot in slots] == [
        (date(2026, 12, 24), 12, 12), (date(2027, 1, 21), 12, 24),
        (date(2027, 2, 18), 2, 26)]
    assert enrolment.scheduled_tablets == 26
    assert enrolment.planned_cost_minor == 2500 + 26 * 15
    assert enrolment.cost_minor(12) == 2500 + 180
    daily = make_enrolment(doses_per_week=7, duration_days=90)
    assert [slot.tablets for slot in dispensing_schedule(daily)] == [28, 28, 28, 6]
    assert daily.scheduled_tablets == 90
