"""CLI flows for sessions, donations, assessments and reactions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import ACTOR, cli_json, cli_text
from veinline.labels import format_label

SESSION_ADD = (
    "session add --id {sid} --site North-Hall --date 2026-12-20 "
    "--starts-at 2026-12-20T09:00 --ends-at 2026-12-20T17:00 "
    "--capacity {capacity} --lead nurse-1"
)
COLLECT = (
    "donation collect --id {did} --donor D-1 --type whole_blood "
    "--volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T10:00"
)


def call(db: Path, command: str, expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, *command.split())


def test_session_lifecycle_and_summary(db_with_donor: Path) -> None:
    payload = call(db_with_donor, SESSION_ADD.format(sid="S-1", capacity=2))
    session = payload["session"]
    assert isinstance(session, dict)
    assert session["session_id"] == "S-1"
    assert session["site_name"] == "North-Hall"
    assert session["session_date"] == "2026-12-20"
    assert session["starts_at"] == "2026-12-20T09:00:00+00:00"
    assert session["ends_at"] == "2026-12-20T17:00:00+00:00"
    assert session["capacity"] == 2
    assert session["lead_actor"] == ACTOR
    assert session["status"] == "planned"
    payload = call(db_with_donor, "session open S-1")
    assert payload["session"]["status"] == "open"  # type: ignore[index]
    _payload = call(db_with_donor, COLLECT.format(did="DON-1") + " --session S-1")
    payload = call(db_with_donor, "session summary S-1")
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["donations_collected"] == 1
    assert summary["by_status"] == {"collected": 1}
    assert summary["by_type"] == {"whole_blood": 1}
    assert summary["places_remaining"] == 1
    assert summary["is_full"] is False
    assert summary["over_by"] == 0
    payload = call(db_with_donor, "session close S-1")
    assert payload["session"]["status"] == "closed"  # type: ignore[index]
    assert payload["summary"]["donations_collected"] == 1  # type: ignore[index]
    payload = call(db_with_donor, "session list --status closed")
    assert payload["count"] == 1
    text = cli_text(db_with_donor, 0, "session", "show", "S-1")
    assert "North-Hall" in text and "closed" in text


def test_session_errors_and_cancel(db: Path) -> None:
    call(db, SESSION_ADD.format(sid="S-1", capacity=2))
    payload = call(db, SESSION_ADD.format(sid="S-2", capacity=2), expect=1)
    assert payload["error"] == "session_overlap"
    payload = call(db, "session show S-404", expect=1)
    assert payload["error"] == "session_not_found"
    payload = call(db, "session close S-1", expect=1)
    assert payload["error"] == "invalid_session_transition"
    payload = call(db, "session cancel S-1")
    assert payload["session"]["status"] == "cancelled"  # type: ignore[index]
    payload = cli_json(db, 2, *SESSION_ADD.format(sid="S-3", capacity=9).split())
    assert payload["error"] == "blank_actor"


def test_donation_collect_show_and_lifecycle(db_with_donor: Path) -> None:
    payload = call(db_with_donor, COLLECT.format(did="DON-1"))
    donation = payload["donation"]
    assert isinstance(donation, dict)
    assert donation["donation_id"] == "DON-1"
    assert donation["donor_id"] == "D-1"
    assert donation["donation_type"] == "whole_blood"
    assert donation["status"] == "collected"
    assert donation["blood_group"] == "O-"
    assert donation["volume_ml"] == 450
    assert donation["volume_class"] == "acceptable"
    assert donation["suitable_for_components"] is True
    assert donation["haemoglobin_g_l"] == 140
    assert donation["collected_at"] == "2026-12-20T10:00:00+00:00"
    assert donation["eligibility_reason_codes"] == []
    assert donation["label"] == format_label("DON-1")
    assert donation["session_id"] is None
    payload = call(db_with_donor, "donation quarantine DON-1")
    assert payload["donation"]["status"] == "quarantined"  # type: ignore[index]
    payload = call(db_with_donor, "donation release DON-1")
    assert payload["donation"]["status"] == "released"  # type: ignore[index]
    payload = call(db_with_donor, "donation discard DON-1 --reason too-late", expect=1)
    assert payload["error"] == "invalid_donation_transition"
    payload = call(db_with_donor, "donation list --donor D-1 --status released")
    assert payload["count"] == 1
    text = cli_text(db_with_donor, 0, "donation", "show", "DON-1")
    assert format_label("DON-1") in text


def test_donation_discard_requires_reason(db_with_donor: Path) -> None:
    call(db_with_donor, COLLECT.format(did="DON-1"))
    payload = call(db_with_donor, "donation discard DON-1", expect=2)
    assert payload["error"] == "blank_discard_reason"
    payload = call(db_with_donor, "donation discard DON-1 --reason haemolysed")
    assert payload["donation"]["status"] == "discarded"  # type: ignore[index]
    assert payload["donation"]["notes"] == "discard: haemolysed"  # type: ignore[index]


def test_collect_ineligible_donor_exit_1(db_with_donor: Path) -> None:
    call(db_with_donor, COLLECT.format(did="DON-1"))
    payload = call(db_with_donor, COLLECT.format(did="DON-2"), expect=1)
    assert payload["error"] == "donor_ineligible"
    assert "whole_blood_interval_not_met" in str(payload["message"])
    payload = call(db_with_donor, "donation show DON-2", expect=1)
    assert payload["error"] == "donation_not_found"


def test_label_check_exit_codes(db: Path) -> None:
    label = format_label("DON-1")
    payload = call(db, f"donation label-check {label}")
    assert payload == {
        "label": label,
        "donation_id": "DON-1",
        "valid": True,
        "expected_label": label,
    }
    corrupted = label[:-1] + ("0" if label[-1] != "0" else "1")
    payload = call(db, f"donation label-check {corrupted}", expect=1)
    assert payload["valid"] is False
    assert payload["expected_label"] == label
    payload = call(db, "donation label-check not-a-label!", expect=2)
    assert payload["error"] == "malformed_label"
    text = cli_text(db, 0, "donation", "label-check", label)
    assert "valid" in text


def test_history_and_totals(db_with_donor: Path) -> None:
    call(db_with_donor, COLLECT.format(did="DON-1"))
    history = call(db_with_donor, "donation history D-1")
    assert history["donor_id"] == "D-1"
    assert history["total_donations"] == 1
    assert history["by_type"] == {"whole_blood": 1}
    assert history["by_status"] == {"collected": 1}
    assert history["total_volume_ml"] == 450
    assert history["last_donation_at"] == "2026-12-20T10:00:00+00:00"
    assert history["last_whole_blood_on"] == "2026-12-20"
    assert history["last_platelet_on"] is None
    payload = call(db_with_donor, "donation totals --from 2026-12-01 --to 2026-12-31")
    assert payload["total_donations"] == 1
    assert payload["total_volume_ml"] == 450
    assert payload["totals"] == [
        {
            "donation_type": "whole_blood",
            "status": "collected",
            "donations": 1,
            "volume_ml": 450,
        }
    ]
    payload = call(db_with_donor, "donation totals --from 2026-12-31 --to 2026-12-01", expect=2)
    assert payload["error"] == "bad_date_range"


def test_assess_defer_and_lift_flow(db_with_donor: Path) -> None:
    call(db_with_donor, COLLECT.format(did="DON-1"))
    payload = call(
        db_with_donor,
        "donation assess D-1 --id A-1 --on 2026-12-24 --kind whole_blood --haemoglobin 140",
        expect=1,
    )
    assert payload["assessment_id"] == "A-1"
    assert payload["eligible"] is False
    assert payload["reason_codes"] == ["whole_blood_interval_not_met"]
    assert payload["reassess_on"] == "2027-03-14"
    assert payload["deferral_id"] == "A-1-deferral"
    payload = call(db_with_donor, "donation assessments D-1")
    assert payload["count"] == 1
    assert payload["assessments"][0]["donation_kind"] == "whole_blood"  # type: ignore[index]
    payload = call(db_with_donor, "donation deferrals D-1")
    assert payload["count"] == 1
    assert payload["deferrals"][0]["kind"] == "temporary"  # type: ignore[index]
    assert payload["deferrals"][0]["deferred_until"] == "2027-03-14"  # type: ignore[index]
    payload = call(db_with_donor, "donation lift-deferral A-1-deferral --on 2026-12-25")
    assert payload["deferral"]["lifted_on"] == "2026-12-25"  # type: ignore[index]
    assert payload["deferral"]["lifted_by"] == ACTOR  # type: ignore[index]
    payload = call(
        db_with_donor,
        "donation assess D-1 --id A-2 --on 2026-12-24 --kind platelets --haemoglobin 140",
    )
    assert payload["eligible"] is True
    assert payload["deferral_id"] is None


def test_manual_deferral_commands(db_with_donor: Path) -> None:
    payload = call(
        db_with_donor,
        "donation defer D-1 --id DEF-1 --kind permanent --reason exclusion --on 2026-12-24",
    )
    assert payload["deferral"]["kind"] == "permanent"  # type: ignore[index]
    assert payload["deferral"]["deferred_until"] is None  # type: ignore[index]
    payload = call(db_with_donor, "donation lift-deferral DEF-1 --on 2026-12-25", expect=1)
    assert payload["error"] == "permanent_deferral_cannot_lift"
    text = cli_text(db_with_donor, 0, "donation", "deferrals", "D-1")
    assert "permanent" in text


def test_reaction_flow_and_follow_ups(db_with_donor: Path) -> None:
    call(db_with_donor, COLLECT.format(did="DON-1"))
    payload = call(
        db_with_donor,
        "reaction add --id R-1 --donor D-1 --donation DON-1 --type vasovagal "
        "--severity severe --occurred-at 2026-12-20T10:30 --symptoms fainted "
        "--treatment reclined --follow-up",
    )
    reaction = payload["reaction"]
    assert isinstance(reaction, dict)
    assert reaction["reaction_type"] == "vasovagal"
    assert reaction["severity"] == "severe"
    assert reaction["occurred_at"] == "2026-12-20T10:30:00+00:00"
    assert reaction["resolved_at"] is None
    assert reaction["needs_follow_up"] is True
    assert reaction["follow_up_due_at"] == "2026-12-21T10:30:00+00:00"
    payload = call(db_with_donor, "reaction follow-ups", expect=1)
    assert payload["count"] == 1 and payload["overdue"] == 1
    assert payload["follow_ups"][0]["follow_up_due"] is True  # type: ignore[index]
    payload = call(
        db_with_donor,
        "reaction resolve R-1 --resolved-at 2026-12-21T09:00 --follow-up-notes recovered",
    )
    assert payload["reaction"]["resolved_at"] == "2026-12-21T09:00:00+00:00"  # type: ignore[index]
    assert payload["reaction"]["follow_up_notes"] == "recovered"  # type: ignore[index]
    payload = call(db_with_donor, "reaction follow-ups")
    assert payload["count"] == 0
    payload = call(db_with_donor, "reaction list --donor D-1")
    assert payload["count"] == 1
    text = cli_text(db_with_donor, 0, "reaction", "list", "--donor", "D-1")
    assert "vasovagal" in text


def test_follow_up_not_yet_due_exit_0(db_with_donor: Path) -> None:
    recent = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    _payload = call(
        db_with_donor,
        f"reaction add --id R-9 --donor D-1 --type haematoma --severity moderate "
        f"--occurred-at {recent} --symptoms bruising --follow-up",
    )
    payload = call(db_with_donor, "reaction follow-ups")
    assert payload["count"] == 1 and payload["overdue"] == 0
    assert payload["follow_ups"][0]["follow_up_due"] is False  # type: ignore[index]


def test_bad_inputs_exit_2(db_with_donor: Path) -> None:
    payload = call(
        db_with_donor,
        "donation collect --id DON-1 --donor D-1 --type serum --volume-ml 450 --haemoglobin 140",
        expect=2,
    )
    assert "error" in payload
    payload = call(db_with_donor, "session list --status bogus", expect=2)
    assert "error" in payload
    payload = call(db_with_donor, "donation list --limit 0", expect=2)
    assert payload["error"] == "bad_page"
