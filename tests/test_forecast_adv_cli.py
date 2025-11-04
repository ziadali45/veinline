"""Advanced forecasting CLI: payloads and exit contract."""

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text
from test_forecast_adv_store import seed_demand
from test_operator_cli import seed_cli_registry
from veinline.store import Store

AT = ("--at", "2026-12-24T09:30")
FIT = ("forecast-adv", "fit", "--id", "M-1", "--component-type", "red_cells",
       "--blood-group", "O-", "--history-days", "21", *AT)


def test_fit_predict_zero_history(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *FIT)
    model = payload["model"]
    assert isinstance(model, dict) and model["selected_model"] == "holt-winters"
    assert payload["poor"] is False
    smape = model["smape"]
    assert isinstance(smape, dict) and smape["fraction"] == "0"
    assert model["mape"] is None
    predicted = cli_json(db, 0, "forecast-adv", "predict", "M-1",
                         "--horizon-days", "2",
                         "--event", "2026-12-25:holiday=1/2")
    points = predicted["points"]
    assert isinstance(points, list) and len(points) == 2
    assert points[1]["day"] == "2026-12-25"
    assert points[1]["event_name"] == "holiday"
    factor = points[1]["event_factor"]
    assert isinstance(factor, dict) and factor["fraction"] == "1/2"
    assert "point 0" in cli_text(db, 0, "forecast-adv", "predict", "M-1")


def test_backtest_and_poor_accuracy_exit_1(db: Path) -> None:
    with Store(db) as store:
        seed_demand(store, [0] * 20 + [10])
    poor = cli_json(db, 1, "--actor", ACTOR, *FIT, "--max-smape", "25")
    assert poor["poor"] is True
    accuracy = poor["accuracy"]
    assert isinstance(accuracy, dict)
    smape = accuracy["smape"]
    assert isinstance(smape, dict) and smape["fraction"] == "2/7"
    assert cli_json(db, 1, "forecast-adv", "predict", "M-1")["poor"] is True
    ranked = cli_json(db, 0, "--actor", ACTOR, "forecast-adv", "backtest",
                      "--id", "BT-1", "--component-type", "red_cells",
                      "--blood-group", "O-", "--history-days", "21", *AT)
    candidates = ranked["candidates"]
    assert isinstance(candidates, list) and len(candidates) == 6
    assert candidates[0]["rank"] == 1


def test_unusable_input_and_roles(db: Path) -> None:
    assert_blank_actor(db, *FIT)
    bad_alpha = cli_json(db, 2, "--actor", ACTOR, *FIT, "--alpha", "high")
    assert bad_alpha["error"] == "bad_alpha"
    bad_weight = cli_json(db, 2, "--actor", ACTOR, *FIT, "--alpha", "3/2")
    assert bad_weight["error"] == "bad_alpha"
    cli_json(db, 0, "--actor", ACTOR, *FIT)
    bad_conf = cli_json(db, 2, "forecast-adv", "predict", "M-1",
                        "--confidence", "96")
    assert bad_conf["error"] == "unknown_confidence"
    bad_event = cli_json(db, 2, "forecast-adv", "predict", "M-1",
                         "--event", "2026-12-25")
    assert bad_event["error"] == "bad_event"
    unknown = cli_json(db, 1, "forecast-adv", "predict", "M-9")
    assert unknown["error"] == "model_not_found"
    seed_cli_registry(db)
    denied = cli_json(db, 1, "--actor", "auditor-1", *FIT, "--id", "M-2")
    assert denied["error"] == "permission_denied"
    cli_json(db, 0, "--actor", "auditor-1", "forecast-adv", "predict", "M-1")
