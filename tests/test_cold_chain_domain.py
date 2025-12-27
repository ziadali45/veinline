"""Domain: IQ/OQ/PQ protocols, alarm margins, seasonal due dates."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from conftest import refused
from veinline import cold_chain as cc
from veinline.blood import ComponentType

RED = ComponentType.RED_CELLS
PASS = cc.CheckResult.PASS


def full(stage: cc.QualificationStage) -> tuple[tuple[str, cc.CheckResult], ...]:
    return tuple((item, PASS) for item in cc.PROTOCOLS[stage])


def judge(stage: cc.QualificationStage = cc.QualificationStage.PQ, on: date = date(2026, 12, 24),
          checks: tuple[tuple[str, cc.CheckResult], ...] | None = None, **alarm: object):
    values: dict[str, object] = {"setpoint": Fraction(4), "alarm_low": Fraction(3),
                                 "alarm_high": Fraction(11, 2), "delay_minutes": 5}
    values.update(alarm)
    return cc.assess_qualification(stage, RED, on, full(stage) if checks is None else checks,
                                **values)  # type: ignore[arg-type]


def test_bands_are_exact_and_stage_prerequisites_chain() -> None:
    assert cc.band_for(RED) == (Fraction(2), Fraction(6))
    assert cc.band_for(ComponentType.PLASMA) == (Fraction(-40), Fraction(-25))
    assert cc.QualificationStage.IQ.prerequisite is None
    assert cc.QualificationStage.OQ.prerequisite is cc.QualificationStage.IQ
    assert cc.QualificationStage.PQ.prerequisite is cc.QualificationStage.OQ
    assert [len(cc.PROTOCOLS[stage]) for stage in cc.QualificationStage] == [5, 5, 5]


def test_passing_pq_in_winter_is_due_next_summer() -> None:
    verdict = judge()
    assert verdict.outcome is cc.QualificationOutcome.QUALIFIED
    assert verdict.reason_codes == () and verdict.checks_passed == 5
    assert verdict.season is cc.Season.WINTER and verdict.next_due_on == date(2027, 6, 1)
    assert verdict.alarm.low_margin_celsius == 1
    assert verdict.alarm.high_margin_celsius == Fraction(1, 2)


@pytest.mark.parametrize(("on", "due"), [
    (date(2026, 6, 1), date(2026, 12, 1)), (date(2026, 8, 31), date(2026, 12, 1)),
    (date(2026, 5, 31), date(2026, 12, 1)), (date(2026, 3, 1), date(2026, 6, 1)),
    (date(2026, 12, 1), date(2027, 6, 1)), (date(2026, 9, 2), date(2026, 12, 1)),
    (date(2026, 9, 3), date(2027, 6, 1))])
def test_seasonal_due_is_next_extreme_at_least_90_days_out(on: date, due: date) -> None:
    assert cc.next_seasonal_due(on) == due


def test_iq_never_due_oq_annual_including_leap_day() -> None:
    assert cc.requalification_due(cc.QualificationStage.IQ, date(2026, 12, 24)) is None
    assert cc.requalification_due(cc.QualificationStage.OQ, date(2028, 2, 29)) == date(2029, 2, 28)
    assert [cc.season_of(date(2026, month, 1)) for month in (1, 4, 7, 10)] == [
        cc.Season.WINTER, cc.Season.SPRING, cc.Season.SUMMER, cc.Season.AUTUMN]


def test_missing_and_failed_checks_fail_without_a_due_date() -> None:
    checks = (*full(cc.QualificationStage.IQ)[:3], (cc.PROTOCOLS[cc.QualificationStage.IQ][3],
                                                 cc.CheckResult.FAIL))
    verdict = judge(cc.QualificationStage.IQ, checks=checks)
    assert verdict.outcome is cc.QualificationOutcome.FAILED
    assert verdict.reason_codes == ("protocol_checks_missing", "protocol_check_failed")
    assert verdict.checks_passed == 3 and verdict.next_due_on is None


def test_unknown_and_duplicate_checks_are_recording_errors() -> None:
    refused("unknown_protocol_check", lambda: judge(checks=(("paint_colour", PASS),)))
    item = cc.PROTOCOLS[cc.QualificationStage.PQ][0]
    refused("duplicate_protocol_check", lambda: judge(checks=((item, PASS), (item, PASS))))


def test_alarm_faults_are_all_reported_with_exact_margins() -> None:
    alarm = cc.assess_alarm(RED, setpoint=Fraction(7), alarm_low=Fraction(9, 4),
                         alarm_high=Fraction(23, 4), delay_minutes=16)
    assert not alarm.valid
    assert alarm.reason_codes == ("setpoint_outside_band", "alarm_thresholds_inverted",
                                  "alarm_low_margin_too_small",
                                  "alarm_high_margin_too_small", "alarm_delay_too_long")
    assert alarm.low_margin_celsius == Fraction(1, 4)
    assert alarm.high_margin_celsius == Fraction(1, 4)
    verdict = judge(delay_minutes=30)
    assert verdict.reason_codes == ("alarm_delay_too_long",)


def test_alarm_boundary_margin_and_delay_pass() -> None:
    alarm = cc.assess_alarm(RED, setpoint=Fraction(4), alarm_low=Fraction(5, 2),
                         alarm_high=Fraction(11, 2), delay_minutes=15)
    assert alarm.valid and alarm.reason_codes == ()
    refused("alarm_delay_minutes_out_of_range", lambda: cc.assess_alarm(
        RED, setpoint=Fraction(4), alarm_low=Fraction(3), alarm_high=Fraction(5),
        delay_minutes=-1))
    refused("implausible_setpoint", lambda: judge(setpoint=Fraction(61)))
