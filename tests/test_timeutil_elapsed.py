"""The shared whole-minutes arithmetic rostering/appointments use."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from veinline.timeutil import elapsed_minutes

START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)


def test_elapsed_minutes_counts_whole_minutes() -> None:
    assert elapsed_minutes(START, START) == 0
    assert elapsed_minutes(START, START + timedelta(minutes=45)) == 45
    assert elapsed_minutes(START, START + timedelta(hours=7)) == 420


def test_elapsed_minutes_truncates_seconds() -> None:
    assert elapsed_minutes(START, START + timedelta(minutes=1, seconds=59)) == 1
    assert elapsed_minutes(START, START + timedelta(seconds=59)) == 0


def test_elapsed_minutes_negative_spans_floor() -> None:
    # Night-window overlap arithmetic relies on this exact behaviour
    # before it clamps at zero: any backwards span is negative.
    assert elapsed_minutes(START, START - timedelta(seconds=30)) == -1
    assert elapsed_minutes(START, START - timedelta(seconds=90)) == -2
    assert elapsed_minutes(START, START - timedelta(minutes=90)) == -90
