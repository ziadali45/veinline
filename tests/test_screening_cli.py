"""Screening CLI surface: payloads, text, and the 0/1/2 exit contract."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, run_cli
from veinline.roles import is_mutation

ON = ("--on", "2026-12-24")


def evaluate(db: Path, expect: int, *flags: str) -> dict[str, object]:
    return cli_json(db, expect, "screening", "evaluate", *ON, *flags)


def record(db: Path, expect: int, screening_id: str = "SCR-1",
           *flags: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "screening", "record", "D-1",
                    "--id", screening_id, *ON, *flags)


def test_questions_and_rules_listings(db: Path) -> None:
    payload = cli_json(db, 0, "screening", "questions")
    assert payload["count"] == 10
    first = payload["questions"][0]  # type: ignore[index]
    assert first["question_id"] == "malaria_travel"
    assert "malaria-risk region" in first["prompt"]
    text = cli_text(db, 0, "screening", "questions")
    assert "medication\tAre you taking" in text
    rules = cli_json(db, 0, "screening", "rules")
    assert rules["catalogue_version"] == "2026.1" and rules["count"] == 30
    by_code = {rule["code"]: rule for rule in rules["rules"]}  # type: ignore[attr-defined]
    assert by_code["tattoo_recent"]["duration_days"] == 120
    assert by_code["risk_injecting_drug_use"]["kind"] == "permanent"
    assert by_code["pregnancy_current"]["duration_days"] is None
    text = cli_text(db, 0, "screening", "rules")
    assert text.startswith("catalogue 2026.1")
    assert "medication_dutasteride_washout\ttemporary\t180" in text


def test_evaluate_eligible_and_deferred(db: Path) -> None:
    payload = evaluate(db, 0)
    assert payload["eligible"] is True and payload["findings"] == []
    assert payload["earliest_eligible_on"] == "2026-12-24"
    deferred = evaluate(db, 1,
                        "--malaria-returned-on", "2026-10-01", "--malaria-region", "Ghana",
                        "--medication", "antibiotic:2026-12-20", "--tattoo-on", "2026-09-01")
    assert deferred["eligible"] is False and deferred["permanent"] is False
    assert deferred["earliest_eligible_on"] == "2026-12-30"
    assert deferred["reassess_on"] == "2026-12-30"
    assert deferred["rule_codes"] == [
        "malaria_travel_recent", "medication_antibiotic_washout", "tattoo_recent"]
    finding = deferred["findings"][0]  # type: ignore[index]
    assert finding["anchor_on"] == "2026-10-01" and finding["eligible_on"] == "2026-12-30"
    text = cli_text(db, 1, "screening", "evaluate", *ON, "--pregnant")
    assert "donor is deferred on 2026-12-24" in text
    assert "pregnancy_current\ttemporary\topen-ended" in text
    assert "reassess on 2027-01-21" in text
    permanent = cli_text(db, 1, "screening", "evaluate", *ON,
                         "--risk-exposure", "injecting_drug_use")
    assert "permanently deferred" in permanent
    assert "risk_injecting_drug_use\tpermanent\tpermanent" in permanent


def test_evaluate_answer_forms(db: Path) -> None:
    payload = cli_json(
        db, 1, "screening", "evaluate", *ON, "--medication", "finasteride:current",
        "--surgery", "minor:2026-12-01", "--illness", "fever:2026-12-15",
        "--vaccination", "live:2026-12-01", "--piercing-on", "2026-12-01",
        "--breastfeeding-ended-on", "2026-12-10",
        "--risk-exposure", "needlestick_injury:2026-12-01")
    assert set(payload["rule_codes"]) == {  # type: ignore[arg-type]
        "medication_finasteride_washout", "surgery_minor_recent", "illness_fever_recent",
        "vaccination_live_recent", "piercing_recent", "breastfeeding_recently_ended",
        "risk_needlestick_recent"}
    assert payload["earliest_eligible_on"] is None  # still taking: open-ended
    delivered = cli_json(db, 1, "screening", "evaluate", *ON, "--delivered-on", "2026-07-01",
                         "--breastfeeding")
    assert delivered["rule_codes"] == ["recent_delivery", "breastfeeding_current"]


def test_evaluate_unusable_answers_exit_2(db: Path) -> None:
    cases = [
        (("--medication", "antibiotic"), "invalid_medication_answer"),
        (("--medication", "mystery:2026-12-01"), "unknown_medication_class"),
        (("--surgery", "major"), "invalid_surgery_answer"),
        (("--surgery", "huge:2026-12-01"), "unknown_surgery_kind"),
        (("--risk-exposure", "needlestick_injury:"), "invalid_risk_exposure_answer"),
        (("--risk-exposure", "needlestick_injury"), "incomplete_risk_exposure_answer"),
        (("--tattoo-on", "2026-12-25"), "screening_date_in_future"),
        (("--malaria-region", "Ghana"), "incomplete_malaria_answer"),
        (("--pregnant", "--delivered-on", "2026-07-01"), "conflicting_pregnancy_answer"),
        (("--tattoo-on", "not-a-date"), "bad_date"),
    ]
    for flags, code in cases:
        payload = evaluate(db, 2, *flags)
        assert payload["error"] == code, flags


def test_record_and_history_flow(db_with_donor: Path) -> None:
    payload = record(db_with_donor, 1, "SCR-1", "--tattoo-on", "2026-09-01",
                     "--notes", "intake form")
    screening = payload["screening"]  # type: ignore[assignment]
    assert screening["deferral_id"] == "SCR-1-deferral"
    assert screening["earliest_eligible_on"] == "2026-12-30"
    assert screening["answers"]["tattoo_on"] == "2026-09-01"
    assert screening["notes"] == "intake form"
    deferrals = cli_json(db_with_donor, 0, "donation", "deferrals", "D-1")
    assert deferrals["count"] == 1
    assert deferrals["deferrals"][0]["deferred_until"] == "2026-12-30"  # type: ignore[index]
    clean = cli_json(db_with_donor, 0, "--actor", ACTOR, "screening", "record", "D-1",
                     "--id", "SCR-2", "--on", "2027-01-05")
    assert clean["screening"]["eligible"] is True  # type: ignore[index]
    history = cli_json(db_with_donor, 0, "screening", "history", "D-1")
    assert history["donor_id"] == "D-1" and history["count"] == 2
    assert [item["screening_id"] for item in history["screenings"]] == ["SCR-1", "SCR-2"]  # type: ignore[attr-defined]
    text = cli_text(db_with_donor, 0, "screening", "history", "D-1")
    assert "SCR-1\t2026-12-24\ttattoo_recent\tdeferral SCR-1-deferral" in text
    assert "SCR-2\t2027-01-05\teligible\tdeferral -" in text


def test_record_refusals_and_empty_history(db_with_donor: Path) -> None:
    assert cli_json(db_with_donor, 0, "screening", "history", "D-1")["count"] == 0
    assert "no screenings recorded" in cli_text(db_with_donor, 0, "screening", "history", "D-1")
    unknown = cli_json(db_with_donor, 1, "--actor", ACTOR, "screening", "record", "D-404",
                       "--id", "SCR-1", *ON)
    assert unknown["error"] == "donor_not_found"
    no_actor = cli_json(db_with_donor, 2, "screening", "record", "D-1", "--id", "SCR-1", *ON)
    assert no_actor["error"] == "blank_actor"
    record(db_with_donor, 0)
    duplicate = record(db_with_donor, 1)
    assert duplicate["error"] == "duplicate_screening"
    code, _ = run_cli(db_with_donor, "screening", "history", "D-404")
    assert code == 1


def test_screening_read_verbs_and_role_enforcement(db_with_donor: Path) -> None:
    for verb in ("questions", "rules", "evaluate", "history"):
        assert not is_mutation([verb])
    assert is_mutation(["record"])
    cli_json(db_with_donor, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "admin-1", "--role", "admin")
    cli_json(db_with_donor, 0, "--actor", "admin-1", "operator", "add",
             "--actor-name", "auditor-1", "--role", "viewer")
    # A viewer may ask and evaluate, but recording needs an operator.
    cli_json(db_with_donor, 0, "--actor", "auditor-1", "screening", "questions")
    cli_json(db_with_donor, 0, "--actor", "auditor-1", "screening", "evaluate", *ON)
    denied = cli_json(db_with_donor, 1, "--actor", "auditor-1", "screening", "record",
                      "D-1", "--id", "SCR-1", *ON)
    assert denied["error"] == "permission_denied"
