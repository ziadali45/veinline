"""Reaction and deferral domain rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from conftest import NOW, TODAY, raises_code
from donation_helpers import COLLECTED_AT, make_deferral, make_reaction
from veinline.deferrals import DeferralKind, validate_assessment_inputs, validate_deferral
from veinline.reactions import ReactionSeverity, ReactionType, validate_reaction


def test_validate_reaction_normalises_text() -> None:
    reaction = make_reaction(symptoms="  dizzy  ")
    cleaned = validate_reaction(reaction, now=NOW)
    assert cleaned.symptoms == "dizzy"
    assert not cleaned.is_resolved
    assert not cleaned.needs_follow_up


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"reaction_id": "bad id"}, "invalid_reaction_id"),
        ({"symptoms": "  "}, "blank_symptoms"),
        ({"occurred_at": NOW + timedelta(hours=2)}, "future_occurred_at"),
        ({"severity": ReactionSeverity.SEVERE}, "severe_reaction_needs_follow_up"),
        ({"donation_id": "bad donation"}, "invalid_donation_id"),
    ],
)
def test_validate_reaction_refuses_inconsistent_records(
    overrides: dict[str, object], code: str
) -> None:
    with raises_code(code):
        validate_reaction(make_reaction(**overrides), now=NOW)  # type: ignore[arg-type]


def test_severe_reaction_with_follow_up_is_accepted() -> None:
    reaction = make_reaction(severity=ReactionSeverity.SEVERE, follow_up_required=True)
    cleaned = validate_reaction(reaction, now=NOW)
    assert cleaned.needs_follow_up
    assert cleaned.follow_up_due_at() == COLLECTED_AT + timedelta(days=1)


def test_resolved_before_occurred_is_refused() -> None:
    reaction = make_reaction()
    resolved = replace(reaction, resolved_at=reaction.occurred_at - timedelta(minutes=5))
    with raises_code("resolved_before_occurred"):
        validate_reaction(resolved, now=NOW)


@pytest.mark.parametrize(
    ("severity", "follow_up", "due_days"),
    [
        (ReactionSeverity.SEVERE, True, 1),
        (ReactionSeverity.MODERATE, True, 3),
        (ReactionSeverity.MILD, True, 7),
    ],
)
def test_follow_up_due_timing(severity: ReactionSeverity, follow_up: bool, due_days: int) -> None:
    reaction = make_reaction(severity=severity, follow_up_required=follow_up)
    due_at = COLLECTED_AT + timedelta(days=due_days)
    assert reaction.follow_up_due_at() == due_at
    assert not reaction.is_follow_up_due(due_at - timedelta(seconds=1))
    assert reaction.is_follow_up_due(due_at)
    assert reaction.is_follow_up_due(due_at + timedelta(days=2))


def test_resolved_reaction_needs_no_follow_up() -> None:
    reaction = make_reaction(severity=ReactionSeverity.SEVERE, follow_up_required=True)
    resolved = replace(reaction, resolved_at=reaction.occurred_at + timedelta(hours=3))
    assert resolved.is_resolved
    assert not resolved.needs_follow_up
    assert not resolved.is_follow_up_due(NOW + timedelta(days=30))
    assert ReactionType.parse("citrate-reaction") is ReactionType.CITRATE_REACTION
    with raises_code("unknown_severity"):
        ReactionSeverity.parse("critical")


def test_validate_deferral_normalises_reason() -> None:
    cleaned = validate_deferral(make_deferral(reason="  recent travel  "))
    assert cleaned.reason == "recent travel"
    assert cleaned.kind is DeferralKind.TEMPORARY


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"deferred_until": None}, "temporary_deferral_without_date"),
        ({"deferred_until": TODAY}, "deferred_until_not_future"),
        ({"deferred_until": TODAY - timedelta(days=1)}, "deferred_until_not_future"),
        ({"reason": " "}, "blank_deferral_reason"),
        ({"deferral_id": "bad id"}, "invalid_deferral_id"),
        (
            {"kind": DeferralKind.PERMANENT, "deferred_until": TODAY + timedelta(days=9)},
            "permanent_deferral_with_date",
        ),
    ],
)
def test_validate_deferral_refuses_incomplete_instructions(
    overrides: dict[str, object], code: str
) -> None:
    with raises_code(code):
        validate_deferral(make_deferral(**overrides))  # type: ignore[arg-type]


def test_permanent_deferral_without_date_is_accepted() -> None:
    deferral = make_deferral(kind=DeferralKind.PERMANENT, deferred_until=None)
    cleaned = validate_deferral(deferral)
    assert cleaned.is_active_on(TODAY)
    assert cleaned.is_active_on(date(2030, 1, 1))
    assert not cleaned.is_active_on(TODAY - timedelta(days=1))


@pytest.mark.parametrize(
    ("day", "active"),
    [
        (TODAY - timedelta(days=1), False),
        (TODAY, True),
        (TODAY + timedelta(days=29), True),
        (TODAY + timedelta(days=30), False),
        (TODAY + timedelta(days=31), False),
    ],
)
def test_temporary_deferral_active_window(day: date, active: bool) -> None:
    deferral = make_deferral(deferred_until=TODAY + timedelta(days=30))
    assert deferral.is_active_on(day) is active


def test_lifted_deferral_is_never_active() -> None:
    deferral = make_deferral()
    lifted = replace(deferral, lifted_on=TODAY + timedelta(days=2), lifted_by="nurse-2")
    assert not lifted.is_active_on(TODAY + timedelta(days=3))
    assert DeferralKind.parse("permanent") is DeferralKind.PERMANENT
    with raises_code("unknown_deferral_kind"):
        DeferralKind.parse("indefinite")


def test_validate_assessment_inputs() -> None:
    validate_assessment_inputs("A-1", "D-1", 140)
    validate_assessment_inputs("A-1", "D-1", None)
    with raises_code("invalid_assessment_id"):
        validate_assessment_inputs("bad id", "D-1", 140)
    with raises_code("haemoglobin_g_l_out_of_range"):
        validate_assessment_inputs("A-1", "D-1", 999)
