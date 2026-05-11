"""Site-eval CLI evaluate: exits 0 keep, 1 drop payload, 2 bad input."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text

EVALUATE = (
    "site-eval", "evaluate", "--id", "SE-1", "--site-id", "SITE-A",
    "--site-name", "Riverside Hall", "--access-minutes", "40",
    "--space-sqm", "180", "--required-space-sqm", "200",
    "--available-power-kw", "45", "--required-power-kw", "50", "--backup-power",
    "--parking-spaces", "36", "--required-parking-spaces", "40",
    "--catchment-population", "80000", "--target-catchment-population", "100000",
    "--donation-stations", "10", "--sessions-held", "12", "--attendees", "720",
    "--donations", "600", "--usable-units", "540", "--total-cost-minor", "900000",
    "--target-donations-per-session", "45", "--max-cost-per-donation-minor", "1600",
    "--at", "2026-12-26T09:00")


def _fraction(payload: dict[str, object], *keys: str) -> object:
    node: object = payload
    for key in keys:
        assert isinstance(node, dict)
        node = node[key]
    assert isinstance(node, dict)
    return node["fraction"]


def test_evaluate_keep_payload_exact(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *EVALUATE)
    assert _fraction(payload, "assessment", "overall_score") == "67/80"
    assert _fraction(payload, "assessment", "scores", "access", "score") == "3/4"
    assert _fraction(payload, "assessment", "scores", "access", "weight") == "1/4"
    assert _fraction(payload, "assessment", "cost_per_donation_minor") == "1500"
    assert _fraction(payload, "assessment", "cost_per_usable_minor") == "5000/3"
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["recommendation"] == "keep"
    assert assessment["reason_codes"] == []
    assert assessment["trial_verdict"] is None
    evaluation = payload["evaluation"]
    assert isinstance(evaluation, dict) and evaluation["kind"] == "established"
    text = cli_text(db, 0, "--actor", ACTOR,
                    *tuple("SE-2" if part == "SE-1" else part for part in EVALUATE))
    assert "score 67/80" in text and "recommendation keep" in text


def test_evaluate_drop_exits_one_with_payload(db: Path) -> None:
    drop = tuple({"SE-1": "SE-9", "SITE-A": "SITE-D", "40": "90", "180": "80",
                  "45": "20", "36": "10", "80000": "30000", "12": "8",
                  "720": "160", "600": "80", "540": "64",
                  "900000": "400000"}.get(part, part) for part in EVALUATE)
    drop = tuple(part for part in drop if part != "--backup-power")
    payload = cli_json(db, 1, "--actor", ACTOR, *drop)
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    assert assessment["recommendation"] == "drop"
    assert assessment["drop_recommended"] is True
    assert "power_inadequate" in assessment["drop_reasons"]  # type: ignore[operator]


def test_evaluate_bad_input_exits_two(db: Path) -> None:
    assert_blank_actor(db, *EVALUATE)
    bad_kind = (*EVALUATE, "--kind", "pop-up")
    assert cli_json(db, 2, "--actor", ACTOR, *bad_kind)["error"] == "unknown_site_kind"
    bad_history = tuple("721" if part == "600" else part for part in EVALUATE)
    assert cli_json(db, 2, "--actor", ACTOR, *bad_history)["error"] == \
        "donations_exceed_attendees"
    cli_json(db, 0, "--actor", ACTOR, *EVALUATE)
    assert cli_json(db, 1, "--actor", ACTOR, *EVALUATE)["error"] == \
        "duplicate_evaluation"  # conflict with recorded state
