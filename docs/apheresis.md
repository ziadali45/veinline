# Apheresis appointment scheduling

Apheresis appointments reserve one machine and one donor for one
procedure. Procedures have fixed lengths — platelet 90 minutes,
plasma 60, red-cell exchange 120 — and every appointment also holds
its machine for a 30-minute turnover buffer after it ends, so the
next booking on that machine may start when the buffer ends, not
when the donor leaves the chair. An appointment must end on the day
it starts.

Machines are registered at a site with the procedures they support
and move between `active`, `maintenance`, and `retired`; retired is
terminal. A machine with upcoming booked appointments cannot leave
`active` — cancel or move those bookings first
(`machine_has_bookings`).

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 apheresis machine-add --id APH-1 --site "North Hall" --procedures platelet,plasma
uv run veinline --db service.db --actor nurse-1 apheresis machine-add --id APH-2 --site "North Hall" --procedures red_cell_exchange,plasma
uv run veinline --db service.db apheresis machine-list --procedure plasma
```

## Booking

Booking checks, in one transaction: the donor and machine exist,
the machine is active and supports the procedure, the start is not
in the past and at most 90 days ahead (`--at` is the booking moment,
defaulting to now), the machine is free including turnover
(`slot_conflict`), the donor is not already booked then
(`donor_double_booked`), and the donor is clear to give: not
deferred, and inside the interval rules. Platelet appointments
follow the eligibility policy's 14-day platelet interval and
24-per-year cap, red-cell exchange its 84-day whole-blood interval,
and plasma a 7-day repeat gap. Intervals count donations and other
held appointments alike, so two platelet bookings a week apart are
refused whichever is made second. A refused booking exits `1` with
the stable error code; unusable input exits `2`.

```bash
uv run veinline --db service.db --actor nurse-1 apheresis book --id APT-1 --donor D-1 --machine APH-1 --procedure platelet --starts-at 2026-12-25T09:00 --at 2026-12-24T09:30
uv run veinline --db service.db --actor nurse-1 apheresis book --id APT-X --donor D-1 --machine APH-1 --procedure plasma --starts-at 2026-12-25T10:45 --at 2026-12-24T09:30 # exit 1
uv run veinline --db service.db apheresis schedule --date 2026-12-25 --site "North Hall"
```

The 10:45 plasma booking is refused because the platelet run ends
at 10:30 and its turnover buffer holds APH-1 until 11:00.

## Appointment lifecycle

Appointments move `booked -> checked_in -> completed`, or from
`booked` to `cancelled` or `no_show`; the last three are terminal.
Check-in opens 60 minutes before the start and closes at the end,
completion and no-show cannot be recorded before the start, and
cancellation needs at least 4 hours' notice
(`cancellation_window_closed`). Cancelled and no-show appointments
free their slot; completed ones keep holding it in the record.

```bash
uv run veinline --db service.db --actor nurse-1 apheresis check-in APT-1 --at 2026-12-25T08:45
uv run veinline --db service.db --actor nurse-1 apheresis complete APT-1 --at 2026-12-25T10:35
uv run veinline --db service.db --actor nurse-1 apheresis book --id APT-2 --donor D-1 --machine APH-1 --procedure plasma --starts-at 2026-12-28T09:00 --at 2026-12-25T11:00
uv run veinline --db service.db --actor nurse-1 apheresis cancel APT-2 --at 2026-12-26T09:00
```

## Utilisation

`utilisation` reports, per machine for one day, held appointments
(booked, checked-in, completed), their procedure minutes, and those
minutes as a percentage of the available day — 480 minutes by
default, or `--available-minutes`. Turnover is not counted as booked
minutes, so a packed day can still read under 100%.

```bash
uv run veinline --db service.db apheresis utilisation --date 2026-12-25
uv run veinline --db service.db --actor tech-1 apheresis machine-status APH-2 --status maintenance --at 2026-12-25T12:00
uv run veinline --db service.db apheresis machine-list --status maintenance
```

Add `--json` before `apheresis` on any of these commands for the
machine-readable payload; appointment payloads include `ends_at` and
`buffered_until` alongside the stored fields. Every mutation needs
the global `--actor` and is written to the audit trail in the same
transaction as the change.
