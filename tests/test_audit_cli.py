"""Audit CLI: exit codes carry the below-target verdict."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, run_cli


def seed_topic_and_cycle(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "audit", "topic-add", "--id", "TOP-1",
             "--kind", "consent", "--title", "Consent recorded", "--standard",
             "Written consent before transfusion", "--target-percent", "90",
             "--criterion", "consent_form", "--criterion", "indication_documented")
    cli_json(db, 0, "--actor", ACTOR, "audit", "cycle-add", "--id", "CYC-1",
             "--topic", "TOP-1", "--period-start", "2026-11-01", "--period-end",
             "2026-11-30", "--sample-criteria", "all red-cell transfusions",
             "--target-sample-size", "20", "--lead", "auditor-1")


def add_case(db: Path, case_id: str, consent: str, indication: str) -> None:
    cli_json(db, 0, "--actor", ACTOR, "audit", "case-add", "CYC-1", "--id", case_id,
             "--case-ref", f"REF-{case_id}", "--finding", f"consent_form={consent}",
             "--finding", f"indication_documented={indication}",
             "--assessed-at", "2026-12-01T09:30")


def test_below_target_analyse_exits_1_with_exact_payload(db: Path) -> None:
    seed_topic_and_cycle(db)
    add_case(db, "CASE-1", "met", "met")
    add_case(db, "CASE-2", "not_met", "not_applicable")
    add_case(db, "CASE-3", "met", "not_applicable")
    payload = cli_json(db, 1, "--actor", ACTOR, "audit", "analyse", "CYC-1",
                       "--at", "2026-12-02T09:30")
    compliance = payload["compliance"]
    assert isinstance(compliance, dict)
    assert compliance["overall"] == {"fraction": "3/4", "numerator": 3,
                                     "denominator": 4, "decimal": "0.75"}
    assert compliance["below_target"] is True
    assert compliance["weak_criteria"] == ["consent_form"]
    # Closing below target without an action plan is refused (exit 1).
    code, text = run_cli(db, "--json", "--actor", ACTOR, "audit", "close", "CYC-1",
                         "--conclusion", "gaps found")
    assert code == 1 and "audit_action_plan_required" in text
    cli_json(db, 0, "--actor", ACTOR, "audit", "action-add", "CYC-1", "--id", "ACT-1",
             "--description", "consent prompt in order set", "--owner", "quality-1",
             "--due", "2027-01-31", "--criterion", "consent_form")
    closed = cli_json(db, 0, "--actor", ACTOR, "audit", "close", "CYC-1",
                      "--conclusion", "action planned", "--at", "2026-12-03T09:30")
    cycle = closed["audit_cycle"]
    assert isinstance(cycle, dict) and cycle["status"] == "closed"


def test_meeting_target_and_reaudit_compare_exit_0(db: Path) -> None:
    seed_topic_and_cycle(db)
    add_case(db, "CASE-1", "not_met", "met")
    cli_json(db, 1, "--actor", ACTOR, "audit", "analyse", "CYC-1")
    cli_json(db, 0, "--actor", ACTOR, "audit", "action-add", "CYC-1", "--id", "ACT-1",
             "--description", "consent prompt", "--owner", "quality-1",
             "--due", "2027-01-31")
    cli_json(db, 0, "--actor", ACTOR, "audit", "close", "CYC-1",
             "--conclusion", "action planned")
    cli_json(db, 0, "--actor", ACTOR, "audit", "cycle-add", "--id", "CYC-2",
             "--topic", "TOP-1", "--period-start", "2026-12-01", "--period-end",
             "2026-12-31", "--sample-criteria", "all red-cell transfusions",
             "--target-sample-size", "20", "--lead", "auditor-1", "--previous", "CYC-1")
    cli_json(db, 0, "--actor", ACTOR, "audit", "case-add", "CYC-2", "--id", "CASE-2",
             "--case-ref", "REF-2", "--finding", "consent_form=met",
             "--finding", "indication_documented=met")
    payload = cli_json(db, 0, "--actor", ACTOR, "audit", "analyse", "CYC-2")
    assert isinstance(payload["compliance"], dict)
    compared = cli_json(db, 0, "audit", "compare", "CYC-2")
    delta = compared["overall_delta"]
    assert isinstance(delta, dict) and delta["fraction"] == "1/2"
    assert compared["improved"] == ["consent_form"]
    assert "CYC-2" in cli_text(db, 0, "audit", "cycles", "--topic", "TOP-1")
    assert "TOP-1" in cli_text(db, 0, "audit", "topics", "--kind", "consent")


def test_unusable_input_exits_2(db: Path) -> None:
    seed_topic_and_cycle(db)
    code, text = run_cli(db, "--json", "--actor", ACTOR, "audit", "case-add", "CYC-1",
                         "--id", "CASE-1", "--case-ref", "REF-1",
                         "--finding", "consent_form")
    assert code == 2 and "bad_finding" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "audit", "topic-add",
                         "--id", "TOP-2", "--kind", "nonsense", "--title", "x",
                         "--standard", "y", "--target-percent", "90",
                         "--criterion", "consent_form")
    assert code == 2 and "unknown_audit_topic_kind" in text
    code, text = run_cli(db, "--json", "audit", "analyse", "CYC-404")
    assert code == 1 and "audit_cycle_not_found" in text
    # Sample on a manual cycle and on an empty transfusion period.
    cli_json(db, 0, "--actor", ACTOR, "audit", "cycle-add", "--id", "CYC-M",
             "--topic", "TOP-1", "--period-start", "2026-11-01", "--period-end",
             "2026-11-30", "--sample-criteria", "ward notes", "--sample-source",
             "manual_cases", "--target-sample-size", "5", "--lead", "auditor-1")
    code, text = run_cli(db, "--json", "audit", "sample", "CYC-M")
    assert code == 1 and "audit_sample_manual" in text
    empty = cli_json(db, 0, "audit", "sample", "CYC-1")
    assert empty["count"] == 0
