# Laboratory QC: material lots, Westgard rules, Levey-Jennings

Internal quality control watches each screening test with
manufactured material at up to three levels — `low`, `normal`,
`high`. A QC lot records the test it watches, its level, the
manufacturer lot number, the assigned target mean and standard
deviation, the reading unit, and its expiry date. An already-expired
lot is refused when booked in, and expired material cannot be run;
the expiry date itself is the last usable day.

Every run measures the material once and is scored against the lot's
targets. Numbers are exact: targets and values are decimals (never
binary floats), and the z-score `(value - mean) / SD` is the exact
fraction those decimals define, printed beside a decimal rounded to
six places. A value sitting exactly on a boundary is decided by
arithmetic, so z of exactly 2.0 triggers nothing.

Westgard-style multirules are evaluated over the lot's own run
history (one lot is one test at one level) in performed order:

| Rule | Outcome | Trigger (latest runs) |
| ---- | ------- | --------------------- |
| `1-2s` | warning | latest \|z\| exceeds 2 |
| `1-3s` | rejection | latest \|z\| exceeds 3 |
| `2-2s` | rejection | latest two both beyond 2s on the same side |
| `R-4s` | rejection | latest two straddle the mean beyond 2s each way |
| `4-1s` | rejection | latest four all beyond 1s on the same side |
| `10x` | rejection | latest ten all on the same side of the mean |

Classic `R-4s` is within one analytical run across levels; runs here
are recorded per lot, so the consecutive pair in the lot's series is
the documented adaptation. Every triggered rule is reported,
warning included. Recording a run, asking for `status`, and printing
a `chart-summary` all exit 0 when QC accepts and 1 with the full
payload on a warning or rejection; unusable input exits 2.

A rejection blocks release: while any panel test's current QC level
is rejected, donations whose panel includes that test cannot release
(the panel shows a `qc_rejected` blocking reason naming the level,
lot, and rules), although results may still be recorded. A warning
does not block, and neither does a test with no QC lot or a lot with
no runs yet. Recovery is a later run that accepts again — rejection
is not sticky — or booking in a replacement lot for that test and
level, which supersedes the old lot's verdict in the status while
its history stays readable. That replacement path is also how an
expired rejected lot is cleared, since it can no longer be run.

The walkthrough books in normal and high HIV NAT material, runs the
normal level into a `1-2s` warning and then a `2-2s` rejection,
checks the status and chart, and recovers with an in-control run:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 qc lot-add --id QC-1 --test hiv_nat --level normal --lot-number QC-2026-114 --target-mean 100 --target-sd 5 --unit S/CO --expiry 2027-06-30 --at 2026-12-20T08:00
uv run veinline --db service.db --actor tech-1 qc lot-add --id QC-2 --test hiv_nat --level high --lot-number QC-2026-209 --target-mean 300 --target-sd 15 --unit S/CO --expiry 2027-06-30 --at 2026-12-20T08:05
uv run veinline --db service.db qc lots --test hiv_nat --on 2026-12-24
uv run veinline --db service.db --actor tech-1 qc run QC-1 --value 102.5 --at 2026-12-21T08:00
uv run veinline --db service.db --actor tech-1 qc run QC-1 --value 112.5 --at 2026-12-22T08:00 # exit 1
uv run veinline --db service.db --actor tech-1 qc run QC-1 --value 112.5 --at 2026-12-23T08:00 # exit 1
uv run veinline --db service.db qc status --test hiv_nat --on 2026-12-24 # exit 1
uv run veinline --db service.db qc chart-summary QC-1 # exit 1
uv run veinline --db service.db --actor tech-1 qc run QC-1 --value 100 --at 2026-12-24T08:00
uv run veinline --db service.db qc status --test hiv_nat --on 2026-12-24
uv run veinline --db service.db qc runs QC-1
uv run veinline --db service.db qc chart-summary QC-1 --last 2
```

`chart-summary` is the Levey-Jennings data: one point per run with
its value, z-score, verdict, and rules, plus summary statistics over
the window — count, mean, sample variance, SD, CV%, and bias against
the assigned target mean (absolute and percent). Mean, variance, and
bias are exact fractions; SD and CV% pass through a square root and
are decimals. `--last N` narrows the summary window and the shown
points, but rule verdicts are still evaluated over the full history
up to each point, so a `10x` rejection is never hidden by windowing.
With fewer than two runs in the window the spread fields report
`null` rather than a fabricated zero.
