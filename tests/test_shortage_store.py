"""Shortage store: chained hysteresis, playbook actions, summary."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

import pytest

from conftest import ACTOR, refused
from shortage_helpers import AT, make_action
from veinline.blood import BloodGroup, ComponentType
from veinline.shortage import ActionKind, AlertLevel
from veinline.shortage_store import ShortageStore
from veinline.store import Store


@pytest.fixture()
def shortage(store: Store) -> ShortageStore:
    return ShortageStore(store)


def assess(shortage: ShortageStore, assessment_id: str = "SH-1", *,
           units: int = 40, daily: Fraction = Fraction(10), site: str = "Central",
           component: ComponentType = ComponentType.RED_CELLS, group: BloodGroup = BloodGroup.O_NEG,
           hours: int = 0) -> object:
    return shortage.record_assessment(
        assessment_id, site, component_type=component, blood_group=group,
        available_units=units, daily_use=daily, at=AT + timedelta(hours=hours),
        actor=ACTOR)


def test_record_assessment_round_trips_and_audits(
        store: Store, shortage: ShortageStore) -> None:
    result = assess(shortage)
    assert result.level is AlertLevel.AMBER  # type: ignore[attr-defined]
    assert result.cover == Fraction(4)  # type: ignore[attr-defined]
    stored = shortage.get_assessment("SH-1")
    assert stored.daily_use == Fraction(10) and stored.previous_level == ""
    assert stored.actor == ACTOR and stored.blood_group is BloodGroup.O_NEG
    assert shortage.standing_of("SH-1").units_to_green == 10
    audit = store.query("SELECT action, entity_type, entity_id, actor FROM audit_log")
    assert [(row["action"], row["entity_type"], row["entity_id"], row["actor"])
            for row in audit] == [("shortage.assessment", "shortage", "SH-1", ACTOR)]
    refused("duplicate_assessment", lambda: assess(shortage))
    refused("assessment_not_found", lambda: shortage.get_assessment("SH-404"))
    refused("blank_actor", lambda: shortage.record_assessment(
        "SH-2", "Central", component_type=ComponentType.RED_CELLS, blood_group=BloodGroup.O_NEG,
        available_units=40, daily_use=Fraction(10), at=AT, actor=" "))


def test_hysteresis_chains_from_latest_cell_assessment(
        store: Store, shortage: ShortageStore) -> None:
    assess(shortage, "SH-1", units=20)  # red, 2 days
    held = assess(shortage, "SH-2", units=35, hours=6)  # raw amber, exit is 4 days
    assert held.level is AlertLevel.RED and held.direction == "held"  # type: ignore[attr-defined]
    stepped = assess(shortage, "SH-3", units=200, hours=12)  # 20 days: one step
    assert stepped.level is AlertLevel.AMBER  # type: ignore[attr-defined]
    assert stepped.direction == "de-escalated"  # type: ignore[attr-defined]
    assert shortage.get_assessment("SH-3").previous_level == "red"
    green = assess(shortage, "SH-4", units=200, hours=18)
    assert green.level is AlertLevel.GREEN  # type: ignore[attr-defined]
    # A different group is a different cell with no previous level.
    other = assess(shortage, "SH-5", units=200, group=BloodGroup.A_POS, hours=18)
    assert other.direction == "first"  # type: ignore[attr-defined]
    refused("assessment_out_of_order",
            lambda: assess(shortage, "SH-6", units=200, hours=1))


def test_invalid_assessment_stores_nothing(store: Store, shortage: ShortageStore) -> None:
    refused("available_units_out_of_range", lambda: assess(shortage, units=-1))
    refused("implausible_daily_use", lambda: assess(shortage, daily=Fraction(-1)))
    assert shortage.list_assessments() == ()
    assert store.scalar("SELECT COUNT(*) FROM audit_log") == 0


def test_actions_must_fit_playbook_and_log_communications(
        store: Store, shortage: ShortageStore) -> None:
    assess(shortage)  # amber
    appeal = shortage.record_action(make_action(units=10), at=AT, actor=ACTOR)
    assert ActionKind.TARGETED_GROUP_APPEAL not in appeal.missing_after
    comm = shortage.record_action(make_action(
        "ACT-2", kind=ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name="General", channel="email", acknowledged=False),
        at=AT, actor=ACTOR)
    assert comm.cell.level is AlertLevel.AMBER
    assert [a.action_id for a in shortage.communications("SH-1")] == ["ACT-2"]
    assert shortage.missing_for("SH-1") == (
        ActionKind.INTER_SITE_TRANSFER, ActionKind.ELECTIVE_TRIAGE_REVIEW,
        ActionKind.ROUTINE_STOCKTAKE)
    refused("action_not_in_playbook", lambda: shortage.record_action(
        make_action("ACT-3", kind=ActionKind.ELECTIVE_DEFERRAL, units=0),
        at=AT, actor=ACTOR))
    refused("duplicate_action", lambda: shortage.record_action(
        make_action(units=5), at=AT, actor=ACTOR))
    refused("assessment_not_found", lambda: shortage.record_action(
        make_action("ACT-4", "SH-404"), at=AT, actor=ACTOR))
    actions = [row["action"] for row in
               store.query("SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions == ["shortage.assessment", "shortage.action", "shortage.action"]


def test_summary_current_cells_worst_first(store: Store, shortage: ShortageStore) -> None:
    assess(shortage, "SH-1", units=40)  # amber O- red cells
    assess(shortage, "SH-2", units=20, group=BloodGroup.A_POS)  # red
    assess(shortage, "SH-3", units=100, component=ComponentType.PLATELETS,
           daily=Fraction(10))  # 10 days, green platelets
    assess(shortage, "SH-4", units=45, hours=6)  # O- still amber, latest wins
    shortage.record_action(make_action(
        "ACT-1", "SH-2", kind=ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name="General", channel="phone"), at=AT, actor=ACTOR)
    summary = shortage.summary()
    assert [c.record.assessment_id for c in summary.cells] == ["SH-2", "SH-4", "SH-3"]
    assert (summary.total_cells, summary.red_cells, summary.amber_cells,
            summary.green_cells) == (3, 1, 1, 1)
    assert summary.worst_level is AlertLevel.RED and summary.alerting
    assert summary.available_units == 20 + 45 + 100
    assert summary.daily_use == Fraction(30)
    assert summary.units_to_green == 30 + 5 + 0
    assert summary.unacknowledged_communications == 1
    by_component = {item.component_type: item for item in summary.by_component}
    red_cells = by_component[ComponentType.RED_CELLS]
    assert red_cells.cells == 2 and red_cells.units_to_green == 35
    assert by_component[ComponentType.PLATELETS].worst_level is AlertLevel.GREEN
    page = shortage.summary(limit=1, offset=1)
    assert [c.record.assessment_id for c in page.cells] == ["SH-4"]
    assert page.total_cells == 3  # aggregates ignore paging
    only_platelets = shortage.summary(component_type=ComponentType.PLATELETS)
    assert only_platelets.total_cells == 1 and not only_platelets.alerting


def test_empty_summary_and_listing_filters(store: Store, shortage: ShortageStore) -> None:
    summary = shortage.summary()
    assert summary.cells == () and summary.worst_level is None
    assert not summary.alerting and summary.by_component == ()
    refused("bad_page", lambda: shortage.summary(limit=0))
    assess(shortage, "SH-1", units=40)
    assess(shortage, "SH-2", units=100, site="North")
    assert [c.record.assessment_id for c in
            shortage.list_assessments(level=AlertLevel.AMBER)] == ["SH-1"]
    assert [c.record.assessment_id for c in
            shortage.list_assessments(site_name="North")] == ["SH-2"]
    assert shortage.current_cells(site_name="North")[0].level is AlertLevel.GREEN


def test_summary_level_filter_and_incomplete_playbooks(
        shortage: ShortageStore) -> None:
    assess(shortage, "SH-1", units=40)  # amber, no actions recorded
    assess(shortage, "SH-2", units=20, group=BloodGroup.A_POS)  # red
    assess(shortage, "SH-3", units=100, group=BloodGroup.B_POS)  # green
    summary = shortage.summary()
    assert summary.incomplete_cells == 2  # green never counts
    for index, kind in enumerate(
            ["targeted_group_appeal", "inter_site_transfer",
             "elective_triage_review", "routine_stocktake"]):
        shortage.record_action(make_action(
            f"ACT-{index}", "SH-1", kind=ActionKind(kind),
            units=10 if kind in ("targeted_group_appeal",
                                 "inter_site_transfer") else 0),
            at=AT, actor=ACTOR)
    shortage.record_action(make_action(
        "ACT-9", "SH-1", kind=ActionKind.HOSPITAL_NOTIFICATION, units=0,
        hospital_name="General", channel="portal", acknowledged=True),
        at=AT, actor=ACTOR)
    assert shortage.summary().incomplete_cells == 1  # only the red cell
    amber_only = shortage.summary(level=AlertLevel.AMBER)
    assert [c.record.assessment_id for c in amber_only.cells] == ["SH-1"]
    assert amber_only.incomplete_cells == 0 and amber_only.alerting
    green_only = shortage.summary(level=AlertLevel.GREEN)
    assert green_only.total_cells == 1 and not green_only.alerting
