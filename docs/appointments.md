# Donor appointments and session planning

Appointments plan a collection session from its chairs and staff,
book donors into exact slots, and keep a waitlist with a published
promotion order. Capacity is never typed in: it is integer
arithmetic over the session window, and every figure in a summary
(places, weights, expected attendance) is an exact fraction that
can be recomputed by hand.

## Session capacity

A plan states chairs, nurses, screeners, and medical officers for
one site window. One medical officer supervises at most eight
chairs, so usable chairs are `min(chairs, officers * 8)`. Each
donation kind occupies resources for published minutes:

| Kind | Chair | Nurse | Screener | Booking interval |
| --- | ---: | ---: | ---: | ---: |
| `whole_blood` | 45 | 20 | 10 | 84 days |
| `double_red_cells` | 60 | 25 | 10 | 84 days |
| `platelet_apheresis` | 90 | 30 | 10 | 14 days |
| `plasma_apheresis` | 60 | 25 | 10 | 28 days |

Places for a kind are the minimum of usable chairs, nurses, and
screeners each multiplied by the window and divided by their
minutes, floored; the resource that binds is named in the output.
Baseline places are the whole-blood figure. A booking consumes
chair minutes over 45 baseline places as an exact fraction, so a
platelet appointment weighs `2` and a plasma appointment `4/3`.
Overbooking adds `floor(places * overbook_percent / 100)` extra
places; the booking limit is places plus that allowance, never a
rounded estimate. Appointment starts sit on the slot grid
(`--slot-minutes`, default 15), and starts per slot are capped by
screening throughput: `min(usable chairs, screeners * slot / 10)`,
floored. Chair and nurse occupancy are also checked as overlapping
intervals, so a long apheresis booking blocks its chair and nurse
for its full resource minutes.

## Booking rules

Booking re-derives eligibility for the session date from the
donor's real history: permanent or temporary deferral, age, weight,
the kind's interval since the last relevant donation (whole-blood
and double-red-cell appointments share the red-cell interval), and
the platelet annual limit. Haemoglobin is measured at the session,
so it is not a booking reason. An ineligible donor is refused with
every reason code and the earliest date they could book for; a
waitlist place cannot cure ineligibility. A donor may hold only one
active appointment per plan and cannot double-book overlapping
appointments. Starts off the slot grid, or ending after the window,
exit `2` as unusable input.

When weighted places under the booking limit are exhausted, or a
chair, nurse, or slot-start cap binds, the booking is refused with
the capacity reason codes (`session_full`,
`chair_capacity_full_at_slot`, `nurse_capacity_full_at_slot`,
`slot_start_capacity_full`) and exit `1` with the payload still
printed. With `--waitlist` the donor instead joins the waitlist,
also exit `1`, with their position. Promotion order is earliest
request, then lowest no-show score, then appointment id.
Cancelling a confirmed booking rescans the queue, rechecking
interval eligibility at promotion time; a donor who no longer fits
keeps their place without blocking later donors who do.

## No-show score

Every booking stores an exact integer score (0-100) with its factor
snapshot, so an overbooking decision stays auditable: base 10,
plus up to 40 from the donor's own prior no-show rate
(`floor(40 * no_shows / (no_shows + attended))`), 15 for a
first-time donor, lead-time points (7+ days: 4, 14+: 8, 30+: 12),
distance (far 10, moderate 5, unknown 4, near 0), reminder channel
(none 8, post 5, phone 2, sms/email 0), 5 for a weekend start, and
start-hour points (before 08:00: 6, from 17:00: 4), capped at 100.
Bands are low below 25, moderate below 50, high below 75, and
critical from 75. Expected attendance in the summary is the exact
sum of `(100 - score) / 100` over confirmed bookings; a summary
exits `1` when that expectation exceeds real baseline places.

## Reminders

Reminders are scheduled rows, not a promise: confirmation at
booking, a week before, two days before, an extra day-before
reminder for high scores (50+), and a day-of reminder three hours
ahead. A reminder that would land at or before booking, or at or
after the start, is dropped; channel `none` schedules nothing.
Cancelling an appointment cancels its scheduled reminders. The
`reminders` command exits `1` when a listed scheduled reminder is
due at `--at`, and `outcome --result no_show` exits `1` as the
negative answer it is; attended exits `0`.

## Worked example

One chair for one hour is exactly one whole-blood place, so the
second donor is refused, waitlisted, then promoted on cancel:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-06-15 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 appointments session --id PLAN-1 --site "Cairo centre" --date 2027-01-11 --starts-at 2027-01-11T09:00 --ends-at 2027-01-11T10:00 --chairs 1 --nurses 1 --screeners 4 --medical-officers 1 --slot-minutes 15 --overbook-percent 0
uv run veinline --db service.db --actor nurse-1 appointments book --id APT-1 --plan PLAN-1 --donor D-1 --starts-at 2027-01-11T09:00 --booked-at 2027-01-04T09:00 --distance near
uv run veinline --db service.db --actor nurse-1 appointments book --id APT-2 --plan PLAN-1 --donor D-2 --starts-at 2027-01-11T09:15 --booked-at 2027-01-04T09:00 # exit 1
uv run veinline --db service.db --actor nurse-1 appointments book --id APT-2 --plan PLAN-1 --donor D-2 --starts-at 2027-01-11T09:15 --booked-at 2027-01-04T09:00 --waitlist # exit 1
uv run veinline --db service.db appointments waitlist --plan PLAN-1
uv run veinline --db service.db appointments summary --plan PLAN-1 --at 2027-01-04T09:00
uv run veinline --db service.db appointments reminders --appointment APT-1 --at 2027-01-04T09:00 # exit 1
uv run veinline --db service.db --actor nurse-1 appointments cancel APT-1
uv run veinline --db service.db --actor nurse-1 appointments outcome APT-2 --result attended
uv run veinline --db service.db appointments list --plan PLAN-1
```
