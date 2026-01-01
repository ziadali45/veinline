"""Domain: mapping statistics, hot/cold spots, MKT, degree-hours."""

from __future__ import annotations

from fractions import Fraction

import pytest

from cold_chain_helpers import RED, F
from conftest import refused
from veinline import cold_chain as cc
from veinline.blood import ComponentType


def probe(probe_id: str, *readings: str) -> cc.ProbeSeries:
    return cc.ProbeSeries(probe_id, tuple(F(text) for text in readings))


def test_mapping_exact_statistics_and_spots() -> None:
    study = cc.assess_mapping(RED, (probe("P1", "3", "4"), probe("P2", "4", "5"),
                                    probe("P3", "5", "6")), interval_minutes=30)
    assert study.outcome is cc.QualificationOutcome.QUALIFIED and study.reason_codes == ()
    assert study.reading_count == 6 and study.mean_celsius == F(9, 2)
    assert study.variance_celsius2 == F(11, 12) and study.median_celsius == F(9, 2)
    assert (study.minimum_celsius, study.maximum_celsius) == (F(3), F(6))
    assert (study.hot_probe, study.cold_probe) == ("P3", "P1")
    assert study.uniformity_celsius == 2 and study.in_band_fraction == 1
    assert [item.mean_celsius for item in study.probes] == [F(7, 2), F(9, 2), F(11, 2)]
    assert study.probes[0].variance_celsius2 == F(1, 4)
    assert study.excursion.degree_hours_total == 0
    assert study.excursion.disposition is cc.ExcursionDisposition.ACCEPT


def test_mapping_failure_reasons_and_worst_probe_excursion() -> None:
    study = cc.assess_mapping(RED, (probe("P1", "2", "2"), probe("P2", "4", "4"),
                                    probe("P3", "10", "10")), interval_minutes=60)
    assert study.outcome is cc.QualificationOutcome.FAILED
    assert study.reason_codes == ("mapping_readings_out_of_band",
                                  "mapping_uniformity_too_wide",
                                  "mean_kinetic_temperature_out_of_band")
    assert study.uniformity_celsius == 8 and study.in_band_fraction == F(2, 3)
    # Worst probe P3 holds 4 C above band for one step-held hour.
    assert study.excursion.degree_hours_above == 4
    assert study.excursion.degree_hours_below == 0
    assert study.excursion.minutes_outside_band == 60


def test_mapping_shape_refusals() -> None:
    refused("too_few_mapping_probes", lambda: cc.assess_mapping(
        RED, (probe("P1", "3", "4"), probe("P2", "3", "4")), interval_minutes=30))
    refused("mapping_reading_counts_differ", lambda: cc.assess_mapping(
        RED, (probe("P1", "3"), probe("P2", "3"), probe("P3", "3")), interval_minutes=30))
    refused("mapping_reading_counts_differ", lambda: cc.assess_mapping(
        RED, (probe("P1", "3", "4"), probe("P2", "3", "4"), probe("P3", "3")),
        interval_minutes=30))
    refused("duplicate_mapping_probe", lambda: cc.assess_mapping(
        RED, (probe("P1", "3", "4"), probe("P1", "3", "4"), probe("P3", "3", "4")),
        interval_minutes=30))
    refused("invalid_probe_id", lambda: cc.assess_mapping(
        RED, (probe("P 1", "3", "4"), probe("P2", "3", "4"), probe("P3", "3", "4")),
        interval_minutes=30))
    refused("implausible_reading", lambda: cc.assess_mapping(
        RED, (probe("P1", "3", "99"), probe("P2", "3", "4"), probe("P3", "3", "4")),
        interval_minutes=30))


def test_mkt_constant_series_and_warm_weighting() -> None:
    assert cc.mean_kinetic_temperature((F(4), F(4), F(4))) == pytest.approx(4.0, abs=1e-9)
    assert cc.mean_kinetic_temperature((F(2), F(6))) == pytest.approx(4.2432902768, abs=1e-9)
    assert cc.mean_kinetic_temperature((F(2), F(6))) > 4  # above the arithmetic mean
    refused("no_temperature_readings", lambda: cc.mean_kinetic_temperature(()))


@pytest.mark.parametrize(("readings", "interval", "above", "below", "disposition"), [
    (("7", "7", "4"), 60, F(2), F(0), cc.ExcursionDisposition.ACCEPT),
    (("8", "8", "8", "4"), 60, F(6), F(0), cc.ExcursionDisposition.QUARANTINE),
    (("8", "8", "8", "8", "8", "4"), 60, F(10), F(0), cc.ExcursionDisposition.REJECT),
    (("1", "1", "4"), 30, F(0), F(1), cc.ExcursionDisposition.ACCEPT),
    (("12", "4"), 1, F(1, 10), F(0), cc.ExcursionDisposition.REJECT),
    (("6", "2"), 60, F(0), F(0), cc.ExcursionDisposition.ACCEPT)])
def test_excursion_degree_hours_exact(readings: tuple[str, ...], interval: int,
                                      above: Fraction, below: Fraction,
                                      disposition: cc.ExcursionDisposition) -> None:
    result = cc.assess_excursion(RED, tuple(F(text) for text in readings),
                                 interval_minutes=interval)
    assert result.degree_hours_above == above and result.degree_hours_below == below
    assert result.disposition is disposition and result.budget_degree_hours == 4


def test_excursion_last_reading_holds_no_duration_but_peak_counts() -> None:
    result = cc.assess_excursion(RED, (F(4), F(12)), interval_minutes=60)
    assert result.degree_hours_total == 0 and result.minutes_outside_band == 0
    assert result.peak_deviation_celsius == 6
    assert result.disposition is cc.ExcursionDisposition.REJECT
    refused("no_temperature_readings",
            lambda: cc.assess_excursion(RED, (), interval_minutes=60))
    refused("interval_minutes_out_of_range",
            lambda: cc.assess_excursion(RED, (F(4),), interval_minutes=0))


def test_platelet_budget_is_tighter_than_plasma() -> None:
    warm = cc.assess_excursion(ComponentType.PLATELETS, (F(26), F(26), F(22)),
                               interval_minutes=60)
    assert warm.degree_hours_above == 4 and warm.budget_degree_hours == 2
    assert warm.disposition is cc.ExcursionDisposition.QUARANTINE
    frozen = cc.assess_excursion(ComponentType.PLASMA, (F(-20), F(-20), F(-30)),
                                 interval_minutes=60)
    assert frozen.degree_hours_above == 10
    assert frozen.disposition is cc.ExcursionDisposition.QUARANTINE


def test_mapping_odd_reading_count_median_and_excursion_rejection() -> None:
    study = cc.assess_mapping(RED, (probe("P1", "3", "4", "5"), probe("P2", "4", "4", "4"),
                                    probe("P3", "9", "9", "9")), interval_minutes=120)
    assert study.median_celsius == 4 and study.reading_count == 9
    assert study.excursion.degree_hours_above == 12
    assert study.excursion.disposition is cc.ExcursionDisposition.REJECT
    assert "excursion_impact_not_acceptable" in study.reason_codes
