# Advanced demand forecasting

`report forecast` answers with a moving average or simple smoothing.
`forecast-adv` is the deeper bench: additive Holt-Winters exponential
smoothing per component/group cell, judged by backtesting before its
forecasts are trusted, with holiday/event adjustments on named days.
Every level, trend, seasonal index, and accuracy rate is an exact
fraction; nothing passes through a float.

## Holt-Winters fit

`forecast-adv fit` records a model run over issued-unit demand for
complete past days (`--history-days`, default 56, ending yesterday).
The seasonal period defaults to 7 (weekday shape; `--period` for
other cycles). Initialisation uses the first two seasons: level is
the first-season mean, trend the season-mean drift per day, seasonal
indices the first-season deviations. Each later day updates level,
trend, and its seasonal index with weights `--alpha` (default
`3/10`), `--beta` (`1/10`), and `--gamma` (`3/10`), spelled as exact
fractions (`3/10`) or decimals (`0.3`, read exactly). At least two
seasons plus the holdout must be in the window; a shorter history
refuses rather than inventing seasonality.

The stored run freezes the fitted state, the history window, and the
backtest accuracy below. Later issues never rewrite it.

## Backtesting and model selection

Every run is judged by an expanding-window backtest over the last
`--holdout-days` (default 7): each holdout day is forecast from only
the days before it. Accuracy is exact: MAE, MSE, MAPE (zero-demand
days skipped and counted in `mape_days`; `null` when every holdout
day was zero), sMAPE (0 to 2; a 0-forecast of a 0 day contributes
0), and bias, mean(predicted - actual), so a positive bias is
over-forecasting stated plainly.

`forecast-adv backtest` ranks six candidates — three Holt-Winters
weightings (default, responsive, stable), seasonal-naive,
moving-average, and simple exponential — by sMAPE, then MAPE, then
absolute bias, then name, records every candidate's scores beside
the run, and stores the winner's state. `fit --select` does the same
selection under a fit run. Benchmark winners fold into the same
level/trend/seasonal state shape, so `predict` replays any winner
exactly as stored.

When sMAPE exceeds `--max-smape` percent (default 50) the run is
poor: `fit`/`backtest` still record it and exit `1` with the full
payload, and `predict` from a poor run also exits `1`. A poor model
is flagged, never silently trusted or silently dropped.

## Prediction, intervals, events

`forecast-adv predict MODEL` is a read: it replays the stored state
for `--horizon-days` (default 7) starting the day after the history
window ended. Intervals come from the exact residual variance:
half-width at step h is the ceiling of `z * sqrt(variance * h)`
whole units, with tabulated two-sided `--confidence` percents 80,
90, 95 (default), 99 — anything else refuses rather than
interpolating. The lower bound floors at zero; demand cannot be
negative, and the unadjusted base stays in the payload.

Holiday/event adjustments are repeatable
`--event DATE[:NAME]=FACTOR`: `2026-12-25:holiday=1/2` halves that
day (and its interval), `=3/2` is a surge, `=0` a closure. An event
outside the horizon, or two events on one day, refuse rather than
vanish.

## Walkthrough

A new service has no issued-demand history, so the fit is honestly
zero — level, trend, indices, and sMAPE all `0`, MAPE `null` — and
selection still ranks all six candidates against that flat history:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor planner-1 forecast-adv fit --id M-1 --component-type red_cells --blood-group O- --history-days 21 --at 2026-12-24T09:30
uv run veinline --db service.db --actor planner-1 forecast-adv backtest --id BT-1 --component-type red_cells --blood-group O- --history-days 21 --at 2026-12-24T09:30
uv run veinline --db service.db forecast-adv predict M-1 --horizon-days 7 --event 2026-12-25:holiday=1/2
uv run veinline --db service.db --json forecast-adv predict BT-1 --confidence 90
```

`fit` and `backtest` are audited mutations requiring `--actor` (and
the operator role when a registry exists); `predict` is a read.
Unusable input — a weight outside its range, an untabulated
confidence, a stray event day, too little history — exits `2`, and
unknown or duplicate model ids exit `1`, always with a stable error
code and never a silently clamped value.
