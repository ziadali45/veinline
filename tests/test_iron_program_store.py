"""Iron programme persistence: actor, audit, guards, derived summaries."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from conftest import ACTOR, TODAY, make_donor, refused
from test_iron_program_domain import ENROLLED, make_enrolment
from veinline import ferritin as fe
from veinline.ferritin_store import FerritinStore
from veinline.iron_program import Dispensing, FerritinResponse
from veinline.iron_program_store import IronProgramStore
from veinline.store import Store


@pytest.fixture()
def program(store_with_donor: Store) -> IronProgramStore:
    return IronProgramStore(store_with_donor)


def pack(dispense_id: str = "DSP-1", on: date = ENROLLED, dispensed: int = 12,
         taken: int = 0) -> Dispensing:
    return Dispensing(dispense_id, "IP-1", on, dispensed, taken, "")


def enrol(program: IronProgramStore, *, today: date = TODAY, **changes: object) -> None:
    program.enrol(make_enrolment(**changes), donations_last_year=1, actor=ACTOR, today=today)


def seed_assessment(store: Store, assessment_id: str, on: date, eligible: bool) -> None:
    """Prerequisite assessment row; assessment flow is tested elsewhere."""
    store.execute(
        "INSERT INTO donor_assessments (assessment_id, donor_id, assessed_on,"
        " donation_kind, haemoglobin_g_l, eligible, reason_codes, reassess_on, actor)"
        " VALUES (?, 'D-1', ?, 'whole_blood', 140, ?, '[]', NULL, ?)",
        (assessment_id, on.isoformat(), int(eligible), ACTOR))


def test_enrol_round_trips_and_audits(program: IronProgramStore,
                                      store_with_donor: Store) -> None:
    enrol(program)
    stored = program.get_enrolment("IP-1")
    assert stored.actor == ACTOR and stored.baseline_ferritin_ng_ml == Fraction(25)
    assert stored.scheduled_tablets == 26 and stored.planned_cost_minor == 2890
    assert [item.enrolment_id for item in program.list_enrolments("D-1")] == ["IP-1"]
    assert [item.enrolment_id for item in program.list_enrolments()] == ["IP-1"]
    rows = store_with_donor.query(
        "SELECT actor, action, entity_type, entity_id FROM audit_log"
        " WHERE action LIKE 'iron_program.%'")
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (ACTOR, "iron_program.enrol", "iron_program", "IP-1")]
    refused("iron_program_enrolment_not_found", lambda: program.get_enrolment("IP-404"))
    refused("donor_not_found", lambda: program.list_enrolments("D-404"))


def test_enrol_refuses_duplicate_overlap_ineligible_and_blank_actor(
        program: IronProgramStore) -> None:
    enrol(program)
    refused("duplicate_iron_program_enrolment", lambda: enrol(program))
    refused("iron_program_course_overlap",
            lambda: enrol(program, enrolment_id="IP-2", enrolled_on=date(2027, 1, 15),
                          today=date(2027, 1, 15)))
    refused("blank_actor", lambda: program.enrol(
        make_enrolment(enrolment_id="IP-3"), donations_last_year=1, actor=" ", today=TODAY))
    refused("donor_not_found", lambda: enrol(program, enrolment_id="IP-4", donor_id="D-404"))
    refused("iron_program_not_eligible", lambda: enrol(
        program, enrolment_id="IP-5", enrolled_on=date(2027, 3, 1), today=date(2027, 3, 1),
        baseline_ferritin_ng_ml=Fraction(80), baseline_status=fe.IronStatus.ADEQUATE))


def test_second_course_after_first_ends_is_allowed(program: IronProgramStore) -> None:
    enrol(program)  # ends 2027-02-21
    program.enrol(make_enrolment(enrolment_id="IP-2", enrolled_on=date(2027, 2, 22)),
                  donations_last_year=1, actor=ACTOR, today=date(2027, 2, 22))
    assert [item.enrolment_id for item in program.list_enrolments("D-1")] == ["IP-1", "IP-2"]


def test_dispense_guards_totals_and_audits(program: IronProgramStore,
                                           store_with_donor: Store) -> None:
    enrol(program)
    stored = program.dispense(pack(), actor=ACTOR, today=TODAY)
    assert stored.actor == ACTOR
    refused("duplicate_iron_program_dispensing",
            lambda: program.dispense(pack(), actor=ACTOR, today=TODAY))
    refused("iron_program_over_dispense", lambda: program.dispense(
        pack("DSP-2", date(2027, 1, 21), 15, 12), actor=ACTOR, today=date(2027, 1, 21)))
    refused("iron_program_taken_exceeds_dispensed", lambda: program.dispense(
        pack("DSP-2", date(2027, 1, 21), 12, 25), actor=ACTOR, today=date(2027, 1, 21)))
    refused("iron_program_enrolment_not_found", lambda: program.dispense(
        Dispensing("DSP-9", "IP-404", ENROLLED, 1, 0, ""), actor=ACTOR, today=TODAY))
    program.dispense(pack("DSP-2", date(2027, 1, 21), 12, 10),
                     actor=ACTOR, today=date(2027, 1, 21))
    assert [item.dispense_id for item in program.dispensings("IP-1")] == ["DSP-1", "DSP-2"]
    actions = [row[0] for row in store_with_donor.query(
        "SELECT action FROM audit_log WHERE action LIKE 'iron_program.%' ORDER BY rowid")]
    assert actions == ["iron_program.enrol", "iron_program.dispense",
                       "iron_program.dispense"]


def test_summary_derives_adherence_response_cost_effectiveness(
        program: IronProgramStore, store_with_donor: Store) -> None:
    # Baseline year: 4 presentations, 1 deferral. Follow-up: 2, none.
    for index, (on, eligible) in enumerate([
            (date(2026, 2, 1), True), (date(2026, 5, 1), True),
            (date(2026, 8, 1), False), (date(2026, 11, 1), True),
            (date(2027, 1, 10), True), (date(2027, 2, 10), True)]):
        seed_assessment(store_with_donor, f"ASM-{index}", on, eligible)
    enrol(program)
    program.dispense(pack(), actor=ACTOR, today=TODAY)
    program.dispense(pack("DSP-2", date(2027, 1, 21), 12, 10),
                     actor=ACTOR, today=date(2027, 1, 21))
    FerritinStore(store_with_donor).record_result(
        fe.FerritinResult("FER-9", "D-1", Fraction(45), date(2027, 2, 20),
                          "immunoassay", recorded_by=ACTOR),
        actor=ACTOR, today=date(2027, 2, 20))
    summary = program.summary("IP-1", on=date(2027, 2, 21))
    assert summary.adherence.expected_due == 26
    assert summary.adherence.fraction == Fraction(10, 26)
    assert summary.non_adherent
    assert summary.next_dispense is not None
    assert summary.next_dispense.due_on == date(2027, 2, 18)
    assert summary.next_dispense.tablets == 2
    assert summary.followup_result_id == "FER-9"
    assert summary.response is not None
    assert summary.response.response is FerritinResponse.RECOVERED
    assert summary.response.delta_ng_ml == 20
    assert summary.cost_incurred_minor == 2500 + 24 * 15
    effect = summary.effectiveness
    assert effect.baseline_rate == Fraction(1, 4) and effect.followup_rate == 0
    assert effect.relative_reduction == 1
    assert effect.deferrals_avoided == Fraction(1, 2)


def test_programme_summary_pools_costs_and_outcomes(
        program: IronProgramStore, store_with_donor: Store) -> None:
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    enrol(program)
    program.enrol(make_enrolment(enrolment_id="IP-2", donor_id="D-2"),
                  donations_last_year=1, actor=ACTOR, today=TODAY)
    for enrolment_id in ("IP-1", "IP-2"):
        program.dispense(Dispensing(f"DSP-{enrolment_id}", enrolment_id, ENROLLED, 12, 0, ""),
                         actor=ACTOR, today=TODAY)
    pooled = program.programme_summary(on=ENROLLED)
    assert pooled.enrolment_count == 2
    assert pooled.total_cost_minor == 2 * (2500 + 12 * 15)
    assert pooled.cost_per_donor_minor == 2500 + 180
    assert pooled.evaluated_count == 0 and pooled.responder_count == 0
    assert pooled.cost_per_responder_minor is None
    assert pooled.non_adherent_ids == ()  # too early to judge either donor
    assert pooled.effectiveness.baseline_rate is None  # no assessments seeded


def test_empty_programme_summary(store: Store) -> None:
    empty = IronProgramStore(store).programme_summary(on=ENROLLED)
    assert empty.enrolment_count == 0 and empty.cost_per_donor_minor is None
    assert empty.total_cost_minor == 0 and empty.non_adherent_ids == ()
