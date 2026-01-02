# Cold-chain qualification: IQ/OQ/PQ, mapping, excursion impact

Storage equipment earns trust in three stages. Installation
qualification (IQ) proves a fridge, freezer, or platelet incubator
arrived and was installed as specified; operational qualification
(OQ) proves it holds its band and alarms correctly when challenged
empty; performance qualification (PQ) proves it under routine load.
Each stage has a closed five-check protocol, OQ requires the latest
IQ for that equipment and component to have qualified, and PQ
likewise the latest OQ. A missing or failed check, or an alarm fault,
records a failed qualification with every reason code and exits 1 —
the payload is the evidence, not an error.

Alarm thresholds must trip strictly inside the component band with at
least 0.5 °C of warning margin to each bound, either side of a
setpoint that itself sits inside the band, and sound within 15
minutes. Margins are exact fractions of the decimal values recorded.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor engineer-1 equipment add --id EQ-1 --kind fridge --serial FR-1 --location "Cold room" --maintenance-due 2027-06-01
uv run veinline --db service.db --actor engineer-1 cold-chain qualify --id Q-IQ --equipment EQ-1 --component-type red_cells --stage iq --performed-at 2026-12-24T09:30 --checks installed_per_spec:pass,utilities_connected:pass,calibration_certificates:pass,documentation_complete:pass,safety_checks:pass --setpoint 4 --alarm-low 3 --alarm-high 5.5 --alarm-delay-minutes 5
uv run veinline --db service.db --actor engineer-1 cold-chain qualify --id Q-OQ --equipment EQ-1 --component-type red_cells --stage oq --performed-at 2026-12-24T10:30 --checks empty_chamber_mapping:pass,alarm_challenge:pass,door_open_recovery:pass,power_failure_recovery:pass,setpoint_control:pass --setpoint 4 --alarm-low 3 --alarm-high 5.5 --alarm-delay-minutes 5
uv run veinline --db service.db --actor engineer-1 cold-chain qualify --id Q-PQ --equipment EQ-1 --component-type red_cells --stage pq --performed-at 2026-12-24T11:30 --checks loaded_mapping:pass,routine_load_performance:pass,alarm_response_drill:pass,excursion_procedure:pass,staff_training_current:pass --setpoint 4 --alarm-low 3 --alarm-high 5.5 --alarm-delay-minutes 5
```

IQ is once and OQ requalifies annually. PQ is seasonal: a cabinet
mapped in a mild spring has not proved itself against summer heat or
winter cold, so PQ falls due on the next 1 June or 1 December at
least 90 days after the study. The December PQ above is due
2027-06-01.

A mapping study records at least three probes sampling the same
number of exact Celsius readings. Statistics are exact fractions —
mean, population variance, median, hot and cold probe by probe mean,
uniformity (hot minus cold mean, at most half the band width to
qualify), and the in-band fraction. Mean kinetic temperature weights
warm readings exponentially, as degradation does:
MKT = -(ΔH/R) / ln(mean(exp(-ΔH/(R·T)))) over kelvin temperatures
with ΔH = 83.144 kJ/mol. That exponential is transcendental, so MKT
is the one documented approximation; a constant series returns that
constant.

Excursion impact is exact degree-hours outside the band, step-hold
between samples (the last reading holds no duration), split above
and below, judged for the worst probe. Budgets are 4 degree-hours
for whole blood and red cells, 2 for platelets, and 8 for plasma and
cryoprecipitate: within budget accepts, up to twice the budget
quarantines for quality review, and beyond that — or any reading
more than 5 °C outside the band, however brief — rejects.

```bash
uv run veinline --db service.db --actor engineer-1 cold-chain mapping --id MAP-1 --equipment EQ-1 --component-type red_cells --started-at 2026-12-24T12:00 --interval-minutes 30 --probe P1:3,4 --probe P2:4,5 --probe P3:5,6
uv run veinline --db service.db cold-chain summary --on 2026-12-24
uv run veinline --db service.db --actor engineer-1 cold-chain mapping --id MAP-2 --equipment EQ-1 --component-type red_cells --started-at 2026-12-25T12:00 --interval-minutes 30 --probe P1:3,4 --probe P2:4,5 --probe P3:9,9 # exit 1
uv run veinline --db service.db cold-chain summary --on 2026-12-25 # exit 1
```

`cold-chain summary` judges every non-retired storage asset per
component it claims to hold: qualified means the latest IQ, OQ, and
PQ all passed, none is overdue, and the latest mapping qualified
with an acceptable disposition. It exits 1 while anything is
unqualified, overdue, or due within 30 days, and names assets that
have never been qualified at all. Centrifuges and analysers are not
storage and are refused qualification.
