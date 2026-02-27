"""CLI: committee meet/action/summary exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

AGENDA = [part for item in ("kpi_pack", "wastage_review", "incidents",
                            "audit_actions", "policy_review")
          for part in ("--agenda", item)]


@pytest.fixture()
def seeded(db: Path) -> Path:
    cli_json(db, 0, "--actor", ACTOR, "hospital", "add", "--id", "H-1",
             "--name", "North General")
    return db


def meet(db: Path, expect: int = 0, **overrides: str) -> dict[str, object]:
    values = {"--id": "HTC-1", "--hospital": "H-1", "--held-on": "2027-01-15",
              "--chair": "Dr Example", "--attendees": "8", "--quorum": "5",
              "--period-start": "2026-10-01", "--period-end": "2026-12-31",
              "--issued-units": "200", "--wasted-units": "6",
              "--crossmatched-units": "240", "--transfused-units": "160",
              "--transfusion-episodes": "100", "--single-unit-episodes": "70"}
    values.update(overrides)
    argv = [part for pair in values.items() for part in pair]
    return cli_json(db, expect, "--actor", ACTOR, "committee", "meet", "add",
                    *argv, *AGENDA)


def action(db: Path, expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "committee", "action", "add",
                    "--id", "ACT-1", "--meeting", "HTC-1", "--title", "Cut wastage",
                    "--owner", "lab-manager", "--due-on", "2027-02-15")


def summary(db: Path, expect: int, on: str = "2027-03-01") -> dict[str, object]:
    return cli_json(db, expect, "committee", "summary", "--hospital", "H-1",
                    "--on", on)


def test_meet_action_summary_overdue_then_closed(seeded: Path) -> None:
    meeting = meet(seeded)["meeting"]
    assert meeting["quorate"] is True  # type: ignore[index]
    assert meeting["next_due_on"] == "2027-04-15"  # type: ignore[index]
    assert meeting["kpi"]["wastage_rate"] == "3/100"  # type: ignore[index]
    assert meeting["kpi"]["ct_ratio"] == "3/2"  # type: ignore[index]
    assert meeting["kpi"]["single_unit_rate_payload"]["decimal"] == "0.7"  # type: ignore[index]
    added = action(seeded)["action"]
    assert added["hospital_id"] == "H-1" and added["age_days"] == 0  # type: ignore[index]
    overdue = summary(seeded, 1)
    assert overdue["reason_codes"] == ["actions_overdue"]
    assert overdue["overdue_count"] == 1 and overdue["needs_attention"] is True
    assert overdue["overdue"][0]["overdue_days"] == 14  # type: ignore[index]
    assert overdue["overdue"][0]["escalation"] == "owner"  # type: ignore[index]
    assert overdue["closure_rate"] == "0"
    listing = cli_json(seeded, 1, "committee", "action", "list",
                       "--hospital", "H-1", "--on", "2027-03-01")
    assert listing["overdue_count"] == 1
    assert "overdue 14d" in cli_text(seeded, 1, "committee", "summary",
                                     "--hospital", "H-1", "--on", "2027-03-01")
    closed = cli_json(seeded, 0, "--actor", ACTOR, "committee", "action", "close",
                      "ACT-1", "--closed-on", "2027-03-02",
                      "--closure-note", "Fridge audit done")["action"]
    assert closed["status"] == "closed" and closed["overdue_days"] == 15  # type: ignore[index]
    settled = summary(seeded, 0, on="2027-03-03")
    assert settled["closure_rate"] == "1" and settled["needs_attention"] is False
    meetings = cli_json(seeded, 0, "committee", "meet", "list", "--hospital", "H-1")
    assert meetings["count"] == 1


def test_summary_no_meetings_and_meeting_overdue(seeded: Path) -> None:
    empty = summary(seeded, 1)
    assert empty["reason_codes"] == ["no_meetings"] and empty["kpi"] is None
    meet(seeded)
    late = summary(seeded, 1, on="2027-05-01")
    assert late["reason_codes"] == ["meeting_overdue"]
    assert late["cadence"]["days_overdue"] == 16  # type: ignore[index]
    assert late["cadence"]["compliance_payload"]["fraction"] == "1/2"  # type: ignore[index]


def test_cli_refusals_and_roles(seeded: Path) -> None:
    assert meet(seeded, expect=2, **{"--cadence-months": "4"})["error"] == \
        "bad_committee_cadence"
    assert meet(seeded, expect=2, **{"--wasted-units": "201"})["error"] == \
        "wasted_exceeds_issued"
    assert cli_json(seeded, 1, "committee", "summary", "--hospital", "H-9",
                    "--on", "2027-03-01")["error"] == "hospital_not_found"
    assert_blank_actor(seeded, "committee", "meet", "add", "--id", "HTC-1",
                       "--hospital", "H-1", "--held-on", "2027-01-15",
                       "--chair", "Dr", "--attendees", "8", "--quorum", "5",
                       "--period-start", "2026-10-01", "--period-end", "2026-12-31")
    assert is_mutation(["meet", "add"], "committee")
    assert is_mutation(["action", "close"], "committee")
    assert not is_mutation(["meet", "list"], "committee")
    assert not is_mutation(["action", "list"], "committee")
    assert not is_mutation(["summary"], "committee")
