"""Antibody persistence: audited cases, conclusions, evanescence."""

from __future__ import annotations

from datetime import date, datetime, timezone

from conftest import ACTOR, audit_values, refused
from test_antibody_domain import anti_k_panel, case, cell
from veinline import antibody as ab
from veinline.antibody_store import AntibodyStore
from veinline.store import Store

AT = datetime(2027, 1, 10, 9, 0, tzinfo=timezone.utc)


def opened(store: Store, **changes: object) -> AntibodyStore:
    area = AntibodyStore(store)
    area.open_case(case(**changes), at=AT, actor=ACTOR)
    return area


def worked(store: Store) -> AntibodyStore:
    area = opened(store)
    for panel_cell in anti_k_panel():
        area.add_cell(panel_cell, at=AT, actor=ACTOR)
    return area


def test_open_add_cells_and_live_analysis(store: Store) -> None:
    area = worked(store)
    stored = area.get_case("AB-1")
    assert stored.status is ab.CaseStatus.INVESTIGATING
    assert stored.actor == ACTOR
    assert len(area.cells("AB-1")) == 11
    analysis = area.analysis("AB-1")
    assert analysis.identified == ("K",)
    assert analysis.candidates == ("K", "Jka")
    actions = audit_values(store, "action")
    assert actions[0] == "antibody.case"
    assert actions.count("antibody.cell") == 11
    assert "antibody.status" in actions
    assert [item.case_id for item in area.list_cases(
        patient_ref="PAT-9", status=ab.CaseStatus.INVESTIGATING)] == ["AB-1"]
    assert area.list_cases(patient_ref="PAT-404") == ()


def test_conclusion_writes_permanent_history(store: Store) -> None:
    area = worked(store)
    concluded = area.conclude("AB-1", ("K",), at=AT, actor=ACTOR)
    assert concluded.clinically_significant
    assert concluded.antigen_negative_required == ("K",)
    assert area.get_case("AB-1").status is ab.CaseStatus.CONCLUDED
    assert area.conclusion("AB-1") == concluded
    history = area.history("PAT-9")
    assert [record.specificity for record in history] == ["K"]
    assert history[0].source_case_id == "AB-1"
    assert history[0].first_identified_on == date(2027, 1, 10)
    assert area.antigen_negative_requirements("PAT-9") == ("K",)
    # Evanescence: a later negative screen changes nothing.
    area.open_case(case(case_id="AB-2", sample_id="SMP-2",
                        screen_result=ab.ScreenResult.NEGATIVE,
                        opened_on=date(2028, 3, 1)),
                   at=datetime(2028, 3, 1, tzinfo=timezone.utc), actor=ACTOR)
    assert area.antigen_negative_requirements("PAT-9") == ("K",)
    assert "antibody.history" in audit_values(store, "action")


def test_conclusion_refusals(store: Store) -> None:
    area = worked(store)
    # Anti-E is ruled out by the panel; it cannot be signed over.
    refused("antibody_specificity_ruled_out",
            lambda: area.conclude("AB-1", ("E",), at=AT, actor=ACTOR))
    area.conclude("AB-1", ("K",), at=AT, actor=ACTOR)
    refused("duplicate_antibody_conclusion",
            lambda: area.conclude("AB-1", ("K",), at=AT, actor=ACTOR))
    refused("antibody_case_not_accepting_cells",
            lambda: area.add_cell(cell("12", ("K",), (), 1),
                                  at=AT, actor=ACTOR))


def test_history_keeps_earliest_identification(store: Store) -> None:
    area = AntibodyStore(store)
    area.record_history(ab.HistoricalAntibody(
        history_id="HIST-EXT-1", patient_ref="PAT-9", specificity="K",
        first_identified_on=date(2019, 6, 1), clinically_significant=False),
        at=AT, actor=ACTOR)
    # Significance is derived: anti-K cannot be filed insignificant.
    assert area.history("PAT-9")[0].clinically_significant
    area.open_case(case(), at=AT, actor=ACTOR)
    for panel_cell in anti_k_panel():
        area.add_cell(panel_cell, at=AT, actor=ACTOR)
    area.conclude("AB-1", ("K", "Jka"), at=AT, actor=ACTOR)
    history = area.history("PAT-9")
    assert [record.specificity for record in history] == ["K", "Jka"]
    assert history[0].first_identified_on == date(2019, 6, 1)
    assert area.antigen_negative_requirements("PAT-9") == ("K", "Jka")
    refused("duplicate_historical_antibody", lambda: area.record_history(
        ab.HistoricalAntibody(
            history_id="HIST-EXT-2", patient_ref="PAT-9", specificity="K",
            first_identified_on=date(2020, 1, 1)), at=AT, actor=ACTOR))
    refused("duplicate_historical_antibody", lambda: area.record_history(
        ab.HistoricalAntibody(
            history_id="HIST-EXT-1", patient_ref="PAT-7", specificity="E",
            first_identified_on=date(2020, 1, 1)), at=AT, actor=ACTOR))


def test_insignificant_conclusion_writes_no_requirement(store: Store) -> None:
    area = opened(store)
    area.add_cell(cell("1", ("Lea",), (), 1), at=AT, actor=ACTOR)
    area.add_cell(cell("2", ("K",), (), 0), at=AT, actor=ACTOR)
    concluded = area.conclude("AB-1", ("Lea",), at=AT, actor=ACTOR)
    assert not concluded.clinically_significant
    assert area.history("PAT-9") == ()
    assert area.antigen_negative_requirements("PAT-9") == ()


def test_status_moves_and_refusals(store: Store) -> None:
    area = opened(store)
    refused("duplicate_antibody_case",
            lambda: area.open_case(case(), at=AT, actor=ACTOR))
    refused("antibody_case_not_open", lambda: area.open_case(
        case(case_id="AB-9", status=ab.CaseStatus.INVESTIGATING),
        at=AT, actor=ACTOR))
    refused("antibody_case_not_found", lambda: area.get_case("AB-404"))
    refused("antibody_case_not_found", lambda: area.cells("AB-404"))
    area.add_cell(cell("1", ("K",), (), 2), at=AT, actor=ACTOR)
    refused("duplicate_panel_cell", lambda: area.add_cell(
        cell("1", ("E",), (), 0), at=AT, actor=ACTOR))
    inconclusive = area.mark_inconclusive("AB-1", at=AT, actor=ACTOR)
    assert inconclusive.status is ab.CaseStatus.INCONCLUSIVE
    refused("antibody_case_not_accepting_cells", lambda: area.add_cell(
        cell("2", ("E",), (), 0), at=AT, actor=ACTOR))
    assert area.resume("AB-1", at=AT, actor=ACTOR).status is (
        ab.CaseStatus.INVESTIGATING)
    area.conclude("AB-1", (), at=AT, actor=ACTOR)
    closed = area.close_case("AB-1", at=AT, actor=ACTOR)
    assert closed.status is ab.CaseStatus.CLOSED
    assert closed.closed_on == date(2027, 1, 10)
    area.open_case(case(case_id="AB-3", sample_id="SMP-3"), at=AT, actor=ACTOR)
    assert area.cancel_case("AB-3", at=AT, actor=ACTOR).status is (
        ab.CaseStatus.CANCELLED)
    assert area.conclusion("AB-3") is None


def test_blank_actor_refused(store: Store) -> None:
    area = AntibodyStore(store)
    refused("blank_actor", lambda: area.open_case(case(), at=AT, actor="  "))
    assert area.list_cases() == ()
