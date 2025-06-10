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
