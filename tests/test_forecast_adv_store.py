"""Advanced forecasting store: recorded runs, audit, prediction."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from veinline.blood import BloodGroup, ComponentType
from veinline.forecast_adv import EventAdjustment
from veinline.forecast_adv_store import ForecastAdvStore
from veinline.store import Store
from wastage_helpers import make_location, seed_issued_unit

RC, O_NEG = ComponentType.RED_CELLS, BloodGroup.O_NEG
SPIKE_DEMAND = [0] * 20 + [10]  # quiet history, one spike day


def seed_demand(store: Store, daily: list[int], *, end_day: int = 23) -> None:
    """Issued units per day ending Dec ``end_day``, oldest first."""
    make_location(store)
    serial = 0
    for offset, units in enumerate(daily):
        day = end_day - len(daily) + 1 + offset
        for _ in range(units):
            seed_issued_unit(store, f"U-FA-{serial}",
                             issued_at=datetime(2026, 12, day, 10,
                                                tzinfo=timezone.utc))
            serial += 1


def test_fit_zero_history_exact_and_predict(store: Store) -> None:
    adv = ForecastAdvStore(store)
    result = adv.record_model("M-1", RC, O_NEG, at=NOW, history_days=21,
                           actor=ACTOR, notes="  baseline ")
    record = result.record
    assert store.schema_version >= 46
    assert (record.level, record.trend, record.smape, record.poor) == (0, 0, 0, False)
    assert record.mape is None and record.selected_model == "holt-winters"
    assert record.history_end.isoformat() == "2026-12-23"
    assert record.notes == "baseline" and len(record.seasonal_indices) == 7
    assert [c.candidate_name for c in result.candidates] == ["holt-winters"]
    prediction = adv.predict("M-1", 3)
    assert [p.point for p in prediction.points] == [0, 0, 0]
    assert prediction.points[0].day.isoformat() == "2026-12-24"
    rows = store.query("SELECT action, entity_type, actor FROM audit_log"
                       " WHERE action LIKE 'forecast_adv%'")
    assert [(r["action"], r["entity_type"], r["actor"]) for r in rows] == [
        ("forecast_adv.fit", "forecast_adv", ACTOR)]
    refused("duplicate_model", lambda: adv.record_model(
        "M-1", RC, O_NEG, at=NOW, history_days=21, actor=ACTOR))
    refused("model_not_found", lambda: adv.predict("M-9"))


def test_backtest_selection_records_candidates(store: Store) -> None:
    seed_demand(store, [1, 1, 1, 1, 1, 3, 3] * 3)
    forecasts = ForecastAdvStore(store)
    result = forecasts.record_model("BT-1", RC, O_NEG, at=NOW, kind="backtest",
                                history_days=21,
                                actor=ACTOR)
    assert result.record.kind == "backtest"
    assert result.record.smape == 0 and not result.record.poor
    candidates = forecasts.list_candidates("BT-1")
    assert len(candidates) == 6 and candidates[0].rank == 1
    assert candidates[0].candidate_name == result.record.selected_model
    assert [c.smape for c in candidates] == sorted(c.smape for c in candidates)
    assert [m.model_id for m in forecasts.list_models(component_type=RC)] == ["BT-1"]
    assert forecasts.list_models(blood_group=BloodGroup.A_POS) == ()
    event = EventAdjustment(NOW.date(), "holiday", Fraction(1, 2))
    points = forecasts.predict("BT-1", 7, events=(event,)).points
    assert points[0].event_name == "holiday"
    assert points[0].point == points[0].base / 2


def test_poor_accuracy_flag_and_short_history(store: Store) -> None:
    seed_demand(store, SPIKE_DEMAND)
    runs = ForecastAdvStore(store)
    result = runs.record_model("M-POOR", RC, O_NEG, at=NOW, history_days=21,
                           poor_threshold=Fraction(1, 4), actor=ACTOR)
    assert result.record.smape == Fraction(2, 7) and result.record.poor
    refused("insufficient_history", lambda: runs.record_model(
        "M-SHORT", RC, O_NEG, at=NOW, history_days=14, actor=ACTOR))
    refused("blank_actor", lambda: runs.record_model(
        "M-X", RC, O_NEG, at=NOW, history_days=21, actor=" "))
    later = NOW + timedelta(days=1)
    assert runs.record_model("M-2", RC, O_NEG, at=later, history_days=21,
                         select=True, actor=ACTOR).record.kind == "fit"
