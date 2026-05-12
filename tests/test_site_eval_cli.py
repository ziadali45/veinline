"""Site-eval CLI evaluate: exits 0 keep, 1 drop payload, 2 bad input."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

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


def _drop_tuple() -> tuple[str, ...]:
    """EVALUATE rewritten flag-by-flag into the drop-grade site."""
    values = {"--id": "SE-9", "--site-id": "SITE-D", "--access-minutes": "90",
              "--space-sqm": "80", "--available-power-kw": "20",
              "--parking-spaces": "10", "--catchment-population": "30000",
              "--sessions-held": "8", "--attendees": "160", "--donations": "80",
              "--usable-units": "64", "--total-cost-minor": "400000"}
    rewritten: list[str] = []
    previous = ""
    for part in EVALUATE:
        if part == "--backup-power":
            continue
        rewritten.append(values.get(previous, part))
        previous = part
    return tuple(rewritten)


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
    payload = cli_json(db, 1, "--actor", ACTOR, *_drop_tuple())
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


def _seed_keep_and_drop(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, *EVALUATE)
    cli_json(db, 1, "--actor", ACTOR, *_drop_tuple())


def test_rank_and_summary_exit_one_while_drop_stands(db: Path) -> None:
    _seed_keep_and_drop(db)
    ranked = cli_json(db, 1, "site-eval", "rank")
    sites = ranked["sites"]
    assert isinstance(sites, list) and ranked["count"] == 2
    assert [site["evaluation"]["site_id"] for site in sites] == ["SITE-A", "SITE-D"]  # type: ignore[index]
    assert [site["rank"] for site in sites] == [1, 2]  # type: ignore[index]
    assert ranked["drop_sites"] == ["SITE-D"]
    assert _fraction(sites[1], "score_gap_to_leader") == "641/1200"  # 67/80 - 91/300  # type: ignore[arg-type]
    summary = cli_json(db, 1, "site-eval", "summary")
    assert summary["keep_sites"] == 1 and summary["drop_sites"] == ["SITE-D"]
    assert summary["total_donations"] == 680
    assert _fraction(summary, "cost_per_donation_minor") == "32500/17"
    assert summary["best_site"] == "SITE-A" and summary["worst_site"] == "SITE-D"
    text = cli_text(db, 1, "site-eval", "rank")
    assert "#1" in text and "recommendation drop" in text


def test_summary_one_site_empty_and_unknown(db: Path) -> None:
    assert "no site evaluations" in cli_text(db, 0, "site-eval", "rank")
    assert cli_json(db, 0, "site-eval", "summary")["count"] == 0
    _seed_keep_and_drop(db)
    one = cli_json(db, 0, "site-eval", "summary", "SITE-A")
    assert _fraction(one, "assessment", "overall_score") == "67/80"
    assert cli_json(db, 1, "site-eval", "summary", "SITE-D")["assessment"][
        "recommendation"] == "drop"  # type: ignore[index]
    assert cli_json(db, 1, "site-eval", "summary", "SITE-Z")["error"] == \
        "site_not_found"
    assert cli_json(db, 0, "site-eval", "rank", "--kind", "trial")["count"] == 0
    assert cli_json(db, 2, "site-eval", "rank", "--kind", "pop-up")["error"] == \
        "unknown_site_kind"


def test_roles_classify_evaluate_as_mutation_rank_summary_as_reads() -> None:
    # ``evaluate`` reads in screening but records here; rank/summary read.
    assert is_mutation(["evaluate"], "site-eval") is True
    assert is_mutation(["rank"], "site-eval") is False
    assert is_mutation(["summary"], "site-eval") is False
    assert is_mutation(["evaluate"], "screening") is False
