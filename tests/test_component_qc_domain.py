"""Domain: component QC specifications, sampling, capability."""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline import component_qc as qc
from veinline.blood import ComponentType

F = Fraction
P = qc.QcParameter

PASSING: dict[ComponentType, tuple[tuple[qc.QcParameter, Fraction], ...]] = {
    ComponentType.WHOLE_BLOOD: ((P.VOLUME, F(450)), (P.HAEMOGLOBIN, F(58)),
                                (P.HAEMATOCRIT, F("0.40")), (P.LEUCOCYTE_COUNT, F("0.4"))),
    ComponentType.RED_CELLS: ((P.VOLUME, F(280)), (P.HAEMOGLOBIN, F(52)),
                              (P.HAEMATOCRIT, F("0.60")), (P.LEUCOCYTE_COUNT, F("0.3"))),
    ComponentType.PLASMA: ((P.VOLUME, F(250)), (P.PLATELET_COUNT, F(8)),
                           (P.LEUCOCYTE_COUNT, F("0.2"))),
    ComponentType.PLATELETS: ((P.VOLUME, F(300)), (P.PLATELET_COUNT, F(280)),
                              (P.LEUCOCYTE_COUNT, F("0.5")), (P.PH, F("7.0"))),
    ComponentType.CRYOPRECIPITATE: ((P.VOLUME, F(15)), (P.LEUCOCYTE_COUNT, F("0.1"))),
}


def swapped(component: ComponentType, parameter: qc.QcParameter,
            value: Fraction) -> tuple[tuple[qc.QcParameter, Fraction], ...]:
    return tuple((item, value if item is parameter else measured)
                 for item, measured in PASSING[component])


@pytest.mark.parametrize("component", list(ComponentType))
def test_every_component_panel_passes_with_typical_values(component: ComponentType) -> None:
    verdict = qc.assess_sample(component, PASSING[component])
    assert verdict.passed and verdict.reason_codes == ()
    assert [result.parameter for result in verdict.results] == [
        spec.parameter for spec in qc.specifications_for(component)]


def test_specification_table_exact_limits_and_criteria() -> None:
    red = {spec.parameter: spec for spec in qc.specifications_for(ComponentType.RED_CELLS)}
    assert (red[P.VOLUME].lower_limit, red[P.VOLUME].upper_limit) == (F(220), F(340))
    assert red[P.VOLUME].criterion == F(3, 4)
    assert red[P.HAEMOGLOBIN].lower_limit == F(40) and red[P.HAEMOGLOBIN].upper_limit is None
    assert (red[P.HAEMATOCRIT].lower_limit, red[P.HAEMATOCRIT].upper_limit) == (
        F(1, 2), F(7, 10))
    assert red[P.LEUCOCYTE_COUNT].upper_limit == F(1) and red[P.LEUCOCYTE_COUNT].upper_strict
    platelets = {spec.parameter: spec
                 for spec in qc.specifications_for(ComponentType.PLATELETS)}
    assert platelets[P.PLATELET_COUNT].lower_limit == F(240)
    assert (platelets[P.PH].lower_limit, platelets[P.PH].upper_limit) == (F(32, 5), F(37, 5))
    plasma = {spec.parameter: spec for spec in qc.specifications_for(ComponentType.PLASMA)}
    assert plasma[P.PLATELET_COUNT].upper_limit == F(15)
    assert plasma[P.PLATELET_COUNT].criterion == F(3, 4)
    criteria = {spec.criterion for specs in qc.SPECIFICATIONS.values() for spec in specs}
    assert criteria == {F(3, 4), F(9, 10)}
    sampled = {spec.parameter for specs in qc.SPECIFICATIONS.values() for spec in specs}
    assert sampled == set(qc.QcParameter)
    assert [component for component, specs in qc.SPECIFICATIONS.items()
            if any(spec.parameter is P.PH for spec in specs)] == [ComponentType.PLATELETS]


def test_inclusive_bounds_pass_and_strict_leucocyte_bound_fails() -> None:
    on_bounds = ((P.VOLUME, F(220)), (P.HAEMOGLOBIN, F(40)),
                 (P.HAEMATOCRIT, F("0.70")), (P.LEUCOCYTE_COUNT, F("0.999")))
    assert qc.assess_sample(ComponentType.RED_CELLS, on_bounds).passed
    verdict = qc.assess_sample(ComponentType.RED_CELLS,
                               swapped(ComponentType.RED_CELLS, P.LEUCOCYTE_COUNT, F(1)))
    assert not verdict.passed
    assert verdict.reason_codes == ("leucocyte_count_1e6_out_of_spec",)
    ph_floor = swapped(ComponentType.PLATELETS, P.PH, F("6.4"))
    assert qc.assess_sample(ComponentType.PLATELETS, ph_floor).passed
    ph_below = swapped(ComponentType.PLATELETS, P.PH, F("6.39"))
    assert qc.assess_sample(ComponentType.PLATELETS, ph_below).reason_codes == ("ph_out_of_spec",)


def test_failed_sample_names_every_failed_parameter() -> None:
    measurements = swapped(ComponentType.RED_CELLS, P.VOLUME, F(200))
    measurements = tuple((item, F(35) if item is P.HAEMOGLOBIN else value)
                         for item, value in measurements)
    verdict = qc.assess_sample(ComponentType.RED_CELLS, measurements)
    assert verdict.outcome is qc.SampleOutcome.FAIL
    assert verdict.reason_codes == ("volume_ml_out_of_spec", "haemoglobin_g_out_of_spec")


def test_panel_is_closed_missing_extra_and_duplicate_refused() -> None:
    refused("measurements_missing", lambda: qc.assess_sample(
        ComponentType.PLASMA, PASSING[ComponentType.PLASMA][:-1]))
    refused("parameter_not_sampled", lambda: qc.assess_sample(
        ComponentType.PLASMA, (*PASSING[ComponentType.PLASMA], (P.PH, F(7)))))
    refused("duplicate_measurement", lambda: qc.assess_sample(
        ComponentType.PLASMA, (*PASSING[ComponentType.PLASMA], (P.VOLUME, F(260)))))
    refused("parameter_not_sampled",
            lambda: qc.specification_for(ComponentType.CRYOPRECIPITATE, P.HAEMOGLOBIN))


@pytest.mark.parametrize(("parameter", "value", "code"), [
    (P.HAEMATOCRIT, F(60), "implausible_haematocrit"),
    (P.PH, F(15), "implausible_ph"),
    (P.VOLUME, F(0), "implausible_volume_ml"),
    (P.PLATELET_COUNT, F(-1), "implausible_platelet_count_1e9"),
])
def test_implausible_values_refused_never_clamped(parameter: qc.QcParameter,
                                                  value: Fraction, code: str) -> None:
    component = (ComponentType.PLATELETS if parameter in (P.PH, P.PLATELET_COUNT)
                 else ComponentType.RED_CELLS)
    refused(code, lambda: qc.assess_sample(component, swapped(component, parameter, value)))


@pytest.mark.parametrize(("production", "required"), [
    (0, 0), (1, 1), (2, 2), (4, 4), (100, 4), (399, 4), (400, 4),
    (401, 5), (1000, 10), (1001, 11), (10000, 100),
])
def test_sampling_rule_one_percent_or_four_capped(production: int, required: int) -> None:
    assert qc.required_samples(production) == required


def test_sampling_plan_shortfall_fraction_and_oversampling() -> None:
    short = qc.sampling_plan(1000, 7)
    assert (short.required, short.shortfall, short.met) == (10, 3, False)
    assert short.sampled_fraction == F(7, 1000)
    over = qc.sampling_plan(100, 6)
    assert over.met and over.shortfall == 0 and over.sampled_fraction == F(3, 50)
    empty = qc.sampling_plan(0, 0)
    assert empty.met and empty.sampled_fraction is None and empty.required == 0
    refused("production_out_of_range", lambda: qc.required_samples(-1))
    refused("bad_sampled", lambda: qc.sampling_plan(10, True))


def test_pass_rate_and_criteria_exact_on_the_boundary() -> None:
    assert qc.pass_rate(9, 10) == F(9, 10)
    assert qc.criterion_met(9, 10, qc.CRITERION_90) is True
    assert qc.criterion_met(8, 9, qc.CRITERION_90) is False
    assert qc.criterion_met(3, 4, qc.CRITERION_75) is True
    assert qc.criterion_met(5, 7, qc.CRITERION_75) is False
    assert qc.pass_rate(0, 0) is None
    assert qc.criterion_met(0, 0, qc.CRITERION_90) is None
    refused("passed_exceeds_tested", lambda: qc.pass_rate(5, 4))


def test_month_bounds_december_rolls_the_year() -> None:
    start, end = qc.month_bounds("2026-12")
    assert start == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert end == datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert qc.parse_month("2026-02") == (2026, 2)
    for bad in ("2026-13", "2026-2", "26-02", "2026/02", "2026-00", "abcd-ef"):
        refused("bad_month", lambda bad=bad: qc.parse_month(bad))


def test_parameter_summary_exact_figures_and_marginal_capability() -> None:
    summary = qc.summarise_parameter(ComponentType.RED_CELLS, P.VOLUME,
                                     (F(260), F(280), F(300)))
    assert (summary.tested, summary.passed, summary.failed) == (3, 3, 0)
    assert summary.pass_rate == F(1) and summary.criterion_met is True
    assert summary.mean == F(280) and summary.sample_variance == F(400)
    assert (summary.minimum, summary.maximum) == (F(260), F(300))
    assert summary.cp == pytest.approx(1.0) and summary.cpk == pytest.approx(1.0)
    assert summary.capability == "marginal"


def test_capability_capable_incapable_and_one_sided() -> None:
    capable = qc.summarise_parameter(ComponentType.RED_CELLS, P.VOLUME,
                                     (F(270), F(280), F(290)))
    assert capable.cp == pytest.approx(2.0) and capable.capability == "capable"
    shifted = qc.summarise_parameter(ComponentType.RED_CELLS, P.VOLUME,
                                     (F(320), F(330), F(340)))
    assert shifted.cpk == pytest.approx(1 / 3) and shifted.capability == "incapable"
    one_sided = qc.summarise_parameter(ComponentType.RED_CELLS, P.HAEMOGLOBIN,
                                       (F(50), F(55), F(60)))
    assert one_sided.cp is None and one_sided.cpk == pytest.approx(1.0)
    assert one_sided.sample_variance == F(25)


def test_summary_empty_single_and_zero_variance_not_assessed() -> None:
    empty = qc.summarise_parameter(ComponentType.PLATELETS, P.PH, ())
    assert empty.tested == 0 and empty.pass_rate is None and empty.mean is None
    assert empty.criterion_met is None and empty.capability == "not_assessed"
    single = qc.summarise_parameter(ComponentType.PLATELETS, P.PH, (F(7),))
    assert single.mean == F(7) and single.sample_variance is None and single.cpk is None
    identical = qc.summarise_parameter(ComponentType.PLATELETS, P.PH, (F(7), F(7), F(7)))
    assert identical.sample_variance == F(0) and identical.cp is None
    assert identical.capability == "not_assessed"


def test_summary_counts_failures_against_criterion() -> None:
    values = (F(52),) * 8 + (F(35), F(36))
    summary = qc.summarise_parameter(ComponentType.RED_CELLS, P.HAEMOGLOBIN, values)
    assert (summary.passed, summary.failed) == (8, 2)
    assert summary.pass_rate == F(4, 5) and summary.criterion_met is False
    refused("implausible_haematocrit", lambda: qc.summarise_parameter(
        ComponentType.RED_CELLS, P.HAEMATOCRIT, (F(60),)))
