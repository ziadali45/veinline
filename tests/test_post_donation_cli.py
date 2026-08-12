"""Post-donation CLI: flow, exits, payloads, role verbs."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, seed_donation, seed_unit
from haemovigilance_helpers import seed_issue
from veinline.roles import is_mutation
from veinline.store import Store

AT = "2026-12-24T09:00"


def seeded_db(db: Path) -> Path:
    with Store(db) as store:
        seed_donation(store)
        seed_unit(store, "U-STOCK", "DON-1", status="available")
    return db


def report(db: Path, expect: int, report_id: str = "PDI-1", *,
           onset: str = "2026-12-23", at: str = AT,
           category: str = "illness") -> dict[str, object]:
    return cli_json(
        db, expect, "--actor", ACTOR, "post-donation", "report", report_id,
        "--donor", "D-1", "--donation", "DON-1", "--donated-on", "2026-12-20",
        "--onset", onset, "--category", category, "--details", "fever",
        "--channel", "phone", "--at", at)


def stage(db: Path, expect: int, verb: str, at: str = AT) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "post-donation", verb,
                    "PDI-1", "--at", at)


def test_report_to_close_flow(db: Path) -> None:
    seeded_db(db)
    payload = report(db, 1)  # stock needs quarantine
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["triggered"] is True and assessment["needs_action"] is True
    deferral = assessment["deferral"]
    assert isinstance(deferral, dict) and deferral["until"] == "2027-01-06"
    cli_json(db, 1, "post-donation", "standing", "PDI-1", "--at", AT)
    assert stage(db, 0, "triage")["report"]["status"] == "triaged"  # type: ignore[index]
    actioned = stage(db, 0, "action")
    actions = actioned["actions"]
    assert isinstance(actions, list) and actions[0]["disposition"] == "quarantine"
    with Store(db) as store:
        row = store.query_one(
            "SELECT status FROM component_units WHERE unit_id = 'U-STOCK'")
        assert row is not None and row["status"] == "quarantined"
    letter = cli_json(db, 0, "post-donation", "letter", "PDI-1")
    assert letter["template"] == "deferral"
    assert "U-STOCK" not in str(letter["letter"])
    text = cli_text(db, 0, "post-donation", "letter", "PDI-1")
    assert text.startswith("Dear donor D-1,")
    notified = cli_json(
        db, 0, "--actor", ACTOR, "post-donation", "notify", "N-1",
        "--report", "PDI-1", "--channel", "letter",
        "--dispatched-on", "2026-12-24", "--at", AT)
    notification = notified["notification"]
    assert isinstance(notification, dict)
    assert notification["template"] == "deferral"
    stage(db, 0, "close")
    standing = cli_json(db, 0, "post-donation", "standing", "PDI-1", "--at", AT)
    assert standing["sla"]["breached"] is False  # type: ignore[index]
    assert len(standing["notifications"]) == 1  # type: ignore[arg-type]
    listing = cli_text(db, 0, "post-donation", "list", "--status", "closed")
    assert "PDI-1\tdonor D-1" in listing
    summary = cli_json(db, 0, "post-donation", "summary", "--at", AT)
    assert summary["summary"]["closed"] == 1  # type: ignore[index]
    cli_text(db, 0, "post-donation", "overdue", "--at", AT)


def test_issued_unit_action_exits_one(db: Path) -> None:
    with Store(db) as store:
        seed_donation(store)
        seed_issue(store, "U-ISSUED", order_id="ORD-1")
    report(db, 1)
    stage(db, 0, "triage")
    actioned = stage(db, 1, "action")  # hospital notice owed
    actions = actioned["actions"]
    assert isinstance(actions, list)
    assert actions[0]["disposition"] == "hospital_recall_notice"
    assert actions[0]["hospital_id"] == "H-1"


def test_outside_window_report_exits_zero(db: Path) -> None:
    seeded_db(db)
    payload = report(db, 0, onset="2027-02-01", at="2027-02-02T09:00")
    assessment = payload["assessment"]
    assert isinstance(assessment, dict) and assessment["triggered"] is False
    stage(db, 0, "triage", at="2027-02-02T10:00")
    stage(db, 0, "action", at="2027-02-02T11:00")
    with Store(db) as store:
        row = store.query_one(
            "SELECT status FROM component_units WHERE unit_id = 'U-STOCK'")
        assert row is not None and row["status"] == "available"


def test_overdue_and_summary_breach_exits(db: Path) -> None:
    seeded_db(db)
    report(db, 1, at="2026-12-25T09:00")  # Friday, left received
    cli_json(db, 0, "post-donation", "summary", "--at", "2026-12-28T09:00")
    summary = cli_json(db, 1, "post-donation", "summary",
                       "--at", "2026-12-29T09:00")
    assert summary["summary"]["sla_breached"] == 1  # type: ignore[index]
    overdue = cli_json(db, 1, "post-donation", "overdue",
                       "--at", "2026-12-29T09:00")
    reports = overdue["reports"]
    assert isinstance(reports, list) and reports[0]["report_id"] == "PDI-1"
    standing = cli_json(db, 1, "post-donation", "standing", "PDI-1",
                        "--at", "2026-12-29T09:00")
    assert standing["sla"]["reason_codes"] == ["triage_sla_breached"]  # type: ignore[index]


def test_bad_input_and_blank_actor(db: Path) -> None:
    seeded_db(db)
    bad = cli_json(db, 2, "--actor", ACTOR, "post-donation", "report", "PDI-1",
                   "--donor", "D-1", "--donation", "DON-1",
                   "--donated-on", "2026-12-20", "--onset", "2026-12-23",
                   "--category", "nonsense", "--details", "x",
                   "--channel", "phone", "--at", AT)
    assert bad["error"] == "unknown_pdi_category"
    missing = cli_json(db, 1, "post-donation", "standing", "PDI-9", "--at", AT)
    assert missing["error"] == "pdi_report_not_found"
    assert_blank_actor(db, "post-donation", "report", "PDI-1", "--donor", "D-1",
                       "--donation", "DON-1", "--donated-on", "2026-12-20",
                       "--onset", "2026-12-23", "--category", "illness",
                       "--details", "fever", "--channel", "phone", "--at", AT)


def test_role_verbs() -> None:
    for verb in ("report", "triage", "action", "close", "notify"):
        assert is_mutation([verb], "post-donation")
    for verb in ("letter", "standing", "list", "summary", "overdue"):
        assert not is_mutation([verb], "post-donation")
