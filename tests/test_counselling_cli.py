"""Counselling CLI: exit codes carry the incomplete payload."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor


def _notify(db: Path) -> dict[str, object]:
    register_donor(db)
    return cli_json(db, 1, "--actor", ACTOR, "counselling", "notify", "--id", "N-1",
                    "--donor", "D-1", "--trigger", "confirmed_positive", "--ref", "HIV",
                    "--triggered-on", "2026-12-01")


def test_notify_opens_incomplete_duty_with_deadline(db: Path) -> None:
    payload = _notify(db)
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["state"] == "pending" and assessment["complete"] is False
    notification = assessment["notification"]
    assert isinstance(notification, dict) and notification["due_on"] == "2026-12-08"
    escalation = assessment["escalation"]
    assert isinstance(escalation, dict) and escalation["next_channel"] == "phone"


def test_attempt_escalates_then_contact_awaits_counselling(db: Path) -> None:
    _notify(db)
    payload = cli_json(db, 1, "--actor", ACTOR, "counselling", "attempt", "--id", "A-1",
                       "--notification", "N-1", "--channel", "phone", "--outcome",
                       "no_answer", "--at", "2026-12-01T10:00")
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    escalation = assessment["escalation"]
    assert isinstance(escalation, dict)
    assert escalation["next_action"] == "retry" and escalation["next_channel"] == "sms"
    assert escalation["next_attempt_on"] == "2026-12-03"
    text = cli_text(db, 1, "--actor", ACTOR, "counselling", "attempt", "--id", "A-2",
                    "--notification", "N-1", "--channel", "phone", "--outcome",
                    "contacted", "--at", "2026-12-03T10:00")
    assert "awaiting_counselling" in text


def test_counselling_cli_refusals_exit_two(db: Path) -> None:
    _notify(db)
    payload = cli_json(db, 2, "--actor", ACTOR, "counselling", "attempt", "--id", "A-1",
                       "--notification", "N-1", "--channel", "letter", "--outcome",
                       "contacted", "--at", "2026-12-01T10:00")
    assert payload["error"] == "outcome_channel_mismatch"
    payload = cli_json(db, 2, "--actor", ACTOR, "counselling", "notify", "--id", "N-2",
                       "--donor", "D-1", "--trigger", "mystery", "--ref", "X")
    assert payload["error"] == "unknown_notification_trigger"


def _contacted(db: Path) -> None:
    _notify(db)
    cli_json(db, 1, "--actor", ACTOR, "counselling", "attempt", "--id", "A-1",
             "--notification", "N-1", "--channel", "phone", "--outcome", "contacted",
             "--at", "2026-12-01T10:00")


def test_session_partner_and_summary_complete_the_duty(db: Path) -> None:
    _contacted(db)
    cli_json(db, 1, "--actor", ACTOR, "counselling", "partner", "--id", "PT-1",
             "--notification", "N-1", "--partner-ref", "PARTNER-1",
             "--created-on", "2026-12-01")
    topics = ("result_meaning,transmission_risk,partner_testing,treatment_referral,"
              "future_donation,confidentiality")
    payload = cli_json(db, 1, "--actor", ACTOR, "counselling", "session", "--id", "S-1",
                       "--notification", "N-1", "--topics", topics, "--referral-to",
                       "sexual-health clinic", "--understanding-confirmed",
                       "--at", "2026-12-02T11:00")
    assert payload["session_complete"] is True and payload["missing_topics"] == []
    assessment = payload["assessment"]
    assert isinstance(assessment, dict) and assessment["state"] == "awaiting_partner_tasks"
    payload = cli_json(db, 0, "--actor", ACTOR, "counselling", "partner-resolve", "PT-1",
                       "--outcome", "notified", "--resolved-on", "2026-12-03")
    assessment = payload["assessment"]
    assert isinstance(assessment, dict) and assessment["complete"] is True
    summary = cli_json(db, 0, "counselling", "summary", "D-1", "--on", "2026-12-04")
    rates = summary["rates"]
    assert isinstance(rates, dict)
    completion = rates["completion_rate"]
    assert isinstance(completion, dict) and completion["fraction"] == "1"


def test_overdue_lists_incomplete_past_deadline_with_rates(db: Path) -> None:
    _notify(db)
    payload = cli_json(db, 0, "counselling", "overdue", "--on", "2026-12-08")
    assert payload["count"] == 0  # the due date itself is in time
    payload = cli_json(db, 1, "counselling", "overdue", "--on", "2026-12-11")
    assert payload["count"] == 1
    overdue = payload["overdue"]
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 3
    rates = payload["rates"]
    assert isinstance(rates, dict) and rates["overdue"] == 1
    by_trigger = payload["by_trigger"]
    assert isinstance(by_trigger, dict) and "confirmed_positive" in by_trigger
    summary = cli_json(db, 1, "counselling", "summary", "D-1", "--on", "2026-12-11")
    assert summary["overdue_count"] == 1 and summary["incomplete_count"] == 1
