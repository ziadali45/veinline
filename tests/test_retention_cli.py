"""Retention CLI: payloads and the exit 0/1/2 contract."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from veinline.roles import is_mutation

AS_OF = ("--as-of", "2026-12-24")

pytest_plugins = ["retention_helpers"]


def test_cohorts_payload_and_text(seeded_db: Path) -> None:
    payload = cli_json(seeded_db, 0, "retention", "cohorts", *AS_OF)
    assert payload["grain"] == "quarter" and payload["donors"] == 5
    assert payload["state_counts"] == {"new": 2, "regular": 1,
                                       "lapsed": 2, "retired": 0}
    assert payload["total_donations"] == 6
    assert payload["total_components"] == 9
    returns = payload["return_after_deferral"]
    assert isinstance(returns, dict)
    assert returns["rate"] == {"fraction": "1", "numerator": 1,
                               "denominator": 1, "decimal": "1"}
    cohorts = payload["cohorts"]
    assert isinstance(cohorts, list)
    assert [row["cohort"] for row in cohorts] == ["2024-Q2", "2025-Q1", "2026-Q4"]
    yearly = cli_json(seeded_db, 0, "retention", "cohorts", *AS_OF, "--grain", "year")
    assert yearly["grain"] == "year"
    text = cli_text(seeded_db, 0, "retention", "cohorts", *AS_OF)
    assert "2024-Q2\tdonors 1\trepeat 1" in text
    assert "return_after_deferral 1 (1/1)" in text
    bad = cli_json(seeded_db, 2, "retention", "cohorts", "--grain", "month")
    assert bad["error"] == "unknown_cohort_grain"
    bad_date = cli_json(seeded_db, 2, "retention", "cohorts", "--as-of", "24-12-2026")
    assert bad_date["error"] == "bad_date"


def test_at_risk_exits_1_with_payload(seeded_db: Path) -> None:
    payload = cli_json(seeded_db, 1, "retention", "at-risk", *AS_OF)
    assert payload["total_at_risk"] == 3 and payload["count"] == 3
    rows = payload["at_risk"]
    assert isinstance(rows, list)
    assert [row["donor_id"] for row in rows] == ["D-4", "D-5", "D-1"]
    lapsed = rows[2]
    assert lapsed["state"] == "lapsed" and lapsed["risk_score"] == 54
    assert lapsed["factors"] == {"recency": 30, "frequency": 14,
                                 "deferral": 3, "distance": 7, "total": 54}
    lifetime = lapsed["lifetime"]
    assert isinstance(lifetime, dict)
    assert lifetime["donations"] == 2 and lifetime["components"] == 3
    assert lifetime["components_per_donation"]["fraction"] == "3/2"
    text = cli_text(seeded_db, 1, "retention", "at-risk", *AS_OF)
    assert "D-1\tlapsed\tscore 54 (high)" in text
    clear = cli_json(seeded_db, 0, "retention", "at-risk", *AS_OF, "--min-score", "99")
    assert clear["total_at_risk"] == 0 and clear["at_risk"] == []
    assert "no donors at risk" in cli_text(
        seeded_db, 0, "retention", "at-risk", *AS_OF, "--min-score", "99")
    invalid = cli_json(seeded_db, 2, "retention", "at-risk", "--min-score", "101")
    assert invalid["error"] == "min_score_out_of_range"


def test_reactivate_creates_campaign(seeded_db: Path) -> None:
    assert_blank_actor(seeded_db, "retention", "reactivate", "--id", "RC-1",
                       "--name", "Winter return", *AS_OF)
    payload = cli_json(seeded_db, 0, "--actor", ACTOR, "retention", "reactivate",
                       "--id", "RC-1", "--name", "Winter return", *AS_OF,
                       "--distance", "D-1:far", "--at", "2026-12-24T10:00")
    campaign = payload["campaign"]
    assert isinstance(campaign, dict)
    assert campaign["campaign_id"] == "RC-1" and campaign["target_count"] == 1
    targets = payload["targets"]
    assert isinstance(targets, list) and targets[0]["donor_id"] == "D-1"
    assert targets[0]["risk_score"] == 59
    snapshots = payload["snapshots"]
    assert isinstance(snapshots, list)
    assert snapshots[0]["risk_band"] == "high"
    text = cli_text(seeded_db, 0, "--actor", ACTOR, "retention", "reactivate",
                    "--id", "RC-2", "--name", "Second wave", *AS_OF)
    assert "RC-2\tSecond wave\ttargets 1" in text
    duplicate = cli_json(seeded_db, 1, "--actor", ACTOR, "retention", "reactivate",
                         "--id", "RC-1", "--name", "Again", *AS_OF)
    assert duplicate["error"] == "duplicate_reactivation_campaign"
    none = cli_json(seeded_db, 1, "--actor", ACTOR, "retention", "reactivate",
                    "--id", "RC-3", "--name", "Strict", *AS_OF,
                    "--min-score", "99")
    assert none["error"] == "no_reactivation_targets"


def test_reactivate_input_errors_exit_2(seeded_db: Path) -> None:
    for entry, code in (("D-1", "bad_distance_entry"),
                        ("D-1:orbit", "unknown_distance_band"),
                        ("D-1:unknown", "unknown_distance_band")):
        payload = cli_json(seeded_db, 2, "--actor", ACTOR, "retention", "reactivate",
                           "--id", "RC-9", "--name", "Bad", *AS_OF,
                           "--distance", entry)
        assert payload["error"] == code, entry
    twice = cli_json(seeded_db, 2, "--actor", ACTOR, "retention", "reactivate",
                     "--id", "RC-9", "--name", "Bad", *AS_OF,
                     "--distance", "D-1:far", "--distance", "D-1:near")
    assert twice["error"] == "duplicate_distance_entry"
    ghost = cli_json(seeded_db, 1, "--actor", ACTOR, "retention", "reactivate",
                     "--id", "RC-9", "--name", "Ghost", *AS_OF,
                     "--distance", "D-404:far")
    assert ghost["error"] == "donor_not_found"


def test_retention_read_verbs_are_not_mutations() -> None:
    assert is_mutation(["cohorts"], "retention") is False
    assert is_mutation(["at-risk"], "retention") is False
    assert is_mutation(["reactivate"], "retention") is True
