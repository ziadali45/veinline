"""Domain: committee action ageing, escalation, summary rates."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction

from committee_helpers import make_action, make_meeting
from conftest import refused
from veinline import committee


def test_ageing_buckets_and_escalation_thresholds() -> None:
    action = make_action()
    assert committee.age_action(action, date(2027, 2, 15)).overdue_days == 0
    aged = committee.age_action(action, date(2027, 3, 20))
    assert (aged.age_days, aged.overdue_days, aged.bucket) == (64, 33, "61_90")
    assert aged.escalation is committee.Escalation.EXECUTIVE
    for priority, days, level in [
            (committee.ActionPriority.ROUTINE, 14, committee.Escalation.OWNER),
            (committee.ActionPriority.ROUTINE, 15, committee.Escalation.CHAIR),
            (committee.ActionPriority.HIGH, 8, committee.Escalation.CHAIR),
            (committee.ActionPriority.CRITICAL, 1, committee.Escalation.CHAIR),
            (committee.ActionPriority.CRITICAL, 8, committee.Escalation.EXECUTIVE)]:
        item = make_action(priority=priority)
        assert committee.age_action(item, item.due_on + timedelta(days=days)).escalation is level


def test_closed_action_stops_ageing_and_refusals() -> None:
    closed = make_action(status=committee.ActionStatus.CLOSED, closed_on=date(2027, 2, 20),
                         closure_note="Fridge audit done")
    aged = committee.age_action(closed, date(2027, 6, 1))
    assert (aged.age_days, aged.overdue_days, aged.escalation) == (36, 5, committee.Escalation.NONE)
    refused("age_before_opened", lambda: committee.age_action(closed, date(2027, 1, 1)))
    cases = [("committee_action_due_before_opened", {"due_on": date(2027, 1, 1)}),
             ("closed_on_required", {"closed_on": None}),
             ("closure_note_required", {"closure_note": "  "}),
             ("closed_before_opened", {"closed_on": date(2027, 1, 1)})]
    for code, overrides in cases:
        refused(code, lambda o=overrides: committee.validate_action(replace(closed, **o)))  # type: ignore[arg-type]
    refused("closure_on_open_action", lambda: committee.validate_action(
        replace(make_action(), closed_on=date(2027, 2, 1))))

def test_summary_exact_closure_and_overdue() -> None:
    meeting = make_meeting()
    done = make_action("ACT-1", status=committee.ActionStatus.CLOSED, closed_on=date(2027, 2, 10),
                       closure_note="Done")
    late = make_action("ACT-2", due_on=date(2027, 2, 1))
    future_close = make_action("ACT-3", status=committee.ActionStatus.CLOSED,
                               closed_on=date(2027, 5, 1), closure_note="Later")
    summary = committee.summarise("H-1", (meeting,), (done, late, future_close), date(2027, 3, 1))
    assert (summary.actions_total, summary.actions_open, summary.actions_closed) == (3, 2, 1)
    assert summary.closure_rate == Fraction(1, 3)
    assert summary.on_time_closure_rate == 1
    assert [item.action.action_id for item in summary.overdue] == ["ACT-2", "ACT-3"]
    assert summary.reason_codes == ("actions_overdue",) and summary.needs_attention
    assert dict(summary.ageing_buckets)["31_60"] == 2
    empty = committee.summarise("H-1", (), (), date(2027, 3, 1))
    assert empty.reason_codes == ("no_meetings",) and empty.closure_rate is None
