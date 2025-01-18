# Donor recruitment campaigns

The `recruitment` commands run targeted donor drives: a campaign
targets one component, optionally one exact blood group and a set of
antigens donors must be typed negative for, over a calendar window
with a goal in units. Campaigns move `draft -> active -> completed`
(or `cancelled` from draft or active); only an active campaign issues
invitations. Each donor is invited at most once per campaign, and an
invitation moves `invited -> responded -> booked -> donated`, with
`declined` and `no_response` as the other endings. Booking straight
from the invitation call is allowed; `donated` is only reachable from
a booking.

Register three donors, type one of them, and opt one out of
recruitment contact entirely:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group O- --date-of-birth 1988-09-14 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donor add --id D-3 --name "Cid Example" --blood-group A+ --date-of-birth 1995-01-30 --sex female --weight-kg 61
uv run veinline --db service.db --actor tech-1 phenotype record D-1 --negative K --positive c --tested-at 2026-12-20T10:00
uv run veinline --db service.db --actor nurse-1 recruitment opt-out D-2 --at 2027-01-02T09:00 --notes "asked at session"
```

## Campaigns and candidate selection

`campaign-add` creates a draft; `campaign-status` activates,
completes, or cancels it; `campaigns` lists them, optionally by
`--status`. Antigen-negative targeting (`--antigen`, repeatable) only
applies to red-cell and whole-blood campaigns, because plasma and
platelet material carries no red-cell antigens to be negative for.

`candidates` previews who may be invited, assessed on `--on`
(default the campaign's first day). Selection excludes donors who
opted out, were already invited to this campaign, are permanently or
currently deferred, fall outside the donor age band, are inside the
donation interval for the target component (whole-blood interval, or
the platelet interval and annual cap for platelet campaigns), do not
match the exact target group, or are untyped or antigen-positive for
a required antigen-negative. Haemoglobin and weight are assessed at
attendance, not at invitation. A donor's preferred channel replaces
the `--channel` default; here D-2 is opted out and D-3 is the wrong
group, so only D-1 is recruitable:

```bash
uv run veinline --db service.db --actor nurse-1 recruitment campaign-add --id CAMP-1 --name "Winter O- drive" --component-type red_cells --blood-group O- --starts-on 2027-01-04 --ends-on 2027-01-31 --goal-units 1
uv run veinline --db service.db --actor nurse-1 recruitment campaign-status CAMP-1 --status active
uv run veinline --db service.db recruitment campaigns --status active
uv run veinline --db service.db recruitment candidates CAMP-1 --channel sms
uv run veinline --db service.db --actor nurse-1 recruitment invite CAMP-1 D-2 --at 2027-01-05T09:30 # exit 1
```

Inviting an opted-out donor refuses with `donor_opted_out` (exit 1),
and inviting through a channel other than the donor's preferred one
refuses with `channel_not_preferred`. The same eligibility rules
guard a single `invite` as guard selection, so nobody selection would
skip can be invited by hand; `--on` assesses eligibility for a later
attendance date, for donors who become interval-eligible during the
window.

## Inviting, responses, and progress

`invite CAMP-1 D-1` invites one donor; `invite CAMP-1 --select 5`
invites up to five selected candidates in donor-id order and exits 1
with its payload when the recruitable pool is smaller than requested.
`invitations` lists invitations by `--campaign`, `--donor`, or
`--status`. `respond` records each answer; the first answer's time is
kept as `responded_at` and never moves, and `no_response` carries no
response time because no answer arrived.

`progress` reports the cumulative funnel — invited, responded,
booked, donated — against the goal, with declined and no-response
counts alongside. Conversion rates are exact fractions (`5/8`), in
text and in JSON (`{"fraction": "5/8", "numerator": 5,
"denominator": 8}`), never floats; a stage nobody reached has rate
`n/a`, while a reached stage with no conversions is exactly `0`.
Progress exits 1 while donated units fall short of the goal:

```bash
uv run veinline --db service.db --actor nurse-1 recruitment invite CAMP-1 --select 1 --channel sms --at 2027-01-05T09:30
uv run veinline --db service.db recruitment invitations --campaign CAMP-1
uv run veinline --db service.db recruitment progress CAMP-1 # exit 1
uv run veinline --db service.db --actor nurse-1 recruitment respond CAMP-1 D-1 --status booked --at 2027-01-05T11:00
uv run veinline --db service.db --actor nurse-1 recruitment respond CAMP-1 D-1 --status donated --at 2027-01-09T10:00
uv run veinline --db service.db recruitment progress CAMP-1
uv run veinline --db service.db --actor nurse-1 recruitment campaign-status CAMP-1 --status completed
```

## Contact preferences and rare-donor campaigns

`opt-out` stops all recruitment contact; `opt-in` allows it again and
can set the preferred channel with `--channel`. Opting out remembers
the preferred channel, so opting back in without `--channel` restores
it. Repeating an opt-out, or an opt-in that changes nothing, refuses
with `already_opted_out` / `already_opted_in`.

A campaign with `--antigen` requirements recruits only donors typed
negative for every listed antigen — untyped donors never match,
because a patient with an antibody needs a tested absence. Draft
campaigns can be previewed with `candidates` before activation:

```bash
uv run veinline --db service.db --actor nurse-1 recruitment opt-in D-2 --channel post --at 2027-01-10T09:00
uv run veinline --db service.db --actor nurse-1 recruitment campaign-add --id CAMP-R --name "K-negative appeal" --component-type red_cells --blood-group O- --antigen K --starts-on 2027-02-01 --ends-on 2027-02-28 --goal-units 4
uv run veinline --db service.db recruitment candidates CAMP-R
```

Only D-1 appears: D-2 is back in contact by post but has no phenotype
on record, and D-3 is the wrong group. Unusable input — an unknown
channel, a backwards campaign window, an antigen target on a plasma
campaign — exits 2 with a stable error code, like every other
command. Add the global `--json` flag for machine-readable output.
