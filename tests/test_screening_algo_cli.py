"""Screening-algo CLI: evaluate/pool exit codes and payloads."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, seed_donation
from veinline import screening_algo as algo
from veinline.store import Store

CLEAR = [arg for marker in algo.PANEL
         for arg in ("--result", f"{marker.value}:nonreactive")]


def _seed(db: Path, *donation_ids: str) -> None:
    with Store(db) as store:
        for donation_id in donation_ids:
            seed_donation(store, donation_id)


def test_evaluate_clear_panel_releases(db: Path) -> None:
    _seed(db, "DON-1")
    payload = cli_json(db, 0, "--actor", ACTOR, "screening-algo", "evaluate",
                       "DON-1", "--id", "EV-1", *CLEAR,
                       "--incidence", "hbv=5,hcv=10,hiv=2,syphilis=20")
    assert payload["decision"] == "release"
    assert payload["missing"] == [] and payload["reasons"] == []
    markers = payload["markers"]
    assert isinstance(markers, list) and len(markers) == 8
    risk = payload["residual_risk"]
    assert isinstance(risk, dict)
    panel_risk = risk["panel"]
    assert isinstance(panel_risk, dict)
    assert panel_risk["fraction"] == "197/9125000"


def test_evaluate_reactive_and_missing_exit_one(db: Path) -> None:
    _seed(db, "DON-1", "DON-2")
    payload = cli_json(db, 1, "--actor", ACTOR, "screening-algo", "evaluate",
                       "DON-1", "--id", "EV-1",
                       "--result", "hbsag:reactive:reactive,nonreactive:negative",
                       *CLEAR[2:])
    assert payload["decision"] == "discard"
    markers = payload["markers"]
    assert isinstance(markers, list)
    assert markers[0]["state"] == "confirmed_negative"
    assert markers[0]["confirmatory_pathway"] == ["donor_reinstatement_review"]
    held = cli_json(db, 1, "--actor", ACTOR, "screening-algo", "evaluate",
                    "DON-2", "--id", "EV-2", "--result", "hbsag:nonreactive")
    assert held["decision"] == "hold"
    assert held["missing"] == [marker.value for marker in algo.PANEL[1:]]


def test_evaluate_bad_input_exit_two(db: Path) -> None:
    _seed(db, "DON-1")
    payload = cli_json(db, 2, "--actor", ACTOR, "screening-algo", "evaluate",
                       "DON-1", "--id", "EV-1", "--result", "hbsag")
    assert payload["error"] == "bad_result_spec"
    payload = cli_json(db, 1, "--actor", ACTOR, "screening-algo", "evaluate",
                       "DON-404", "--id", "EV-2", *CLEAR)
    assert payload["error"] == "donation_not_found"


def test_pool_reactive_partial_and_clear(db: Path) -> None:
    _seed(db, "DON-1", "DON-2", "DON-3")
    payload = cli_json(db, 1, "--actor", ACTOR, "screening-algo", "pool",
                       "--id", "POOL-1", "--marker", "nat_hiv",
                       "--members", "DON-1,DON-2,DON-3", "--result", "reactive",
                       "--individual", "DON-2:reactive,DON-3:nonreactive")
    assert payload["decision"] == "discard"
    assert payload["held"] == ["DON-1"] and payload["discard"] == ["DON-2"]
    assert payload["clear"] == ["DON-3"]
    text = cli_text(db, 0, "--actor", ACTOR, "screening-algo", "pool",
                    "--id", "POOL-2", "--marker", "nat_hcv",
                    "--members", "DON-1,DON-2", "--result", "nonreactive")
    assert "decision release" in text


def test_summary_flagged_and_empty(db: Path) -> None:
    empty = cli_json(db, 0, "screening-algo", "summary")
    assert empty["evaluations"] == 0 and empty["flagged"] is False
    _seed(db, "DON-1")
    cli_json(db, 1, "--actor", ACTOR, "screening-algo", "evaluate", "DON-1",
             "--id", "EV-1",
             "--result", "hbsag:reactive:reactive,reactive:positive", *CLEAR[2:])
    payload = cli_json(db, 1, "screening-algo", "summary")
    assert payload["flagged"] is True
    assert payload["decisions"] == {"discard": 1}
    markers = payload["markers"]
    assert isinstance(markers, list)
    confirmed_yield = markers[0]["confirmed_yield"]
    assert isinstance(confirmed_yield, dict)
    assert confirmed_yield["fraction"] == "1"
    text = cli_text(db, 1, "screening-algo", "summary")
    assert "hbsag\ttested 1" in text


def test_bad_incidence_and_individual_specs(db: Path) -> None:
    _seed(db, "DON-1", "DON-2")
    payload = cli_json(db, 2, "--actor", ACTOR, "screening-algo", "evaluate",
                       "DON-1", "--id", "EV-1", *CLEAR, "--incidence", "hbv")
    assert payload["error"] == "bad_incidence_spec"
    payload = cli_json(db, 2, "--actor", ACTOR, "screening-algo", "pool",
                       "--id", "POOL-1", "--marker", "nat_hiv",
                       "--members", "DON-1,DON-2", "--result", "reactive",
                       "--individual", "DON-1")
    assert payload["error"] == "bad_individual_spec"
