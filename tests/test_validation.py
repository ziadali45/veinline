from datetime import datetime, timezone

from conftest import raises_code
from veinline.blood import ComponentType
from veinline.failures import missing
from veinline.timeutil import (
    format_datetime,
    parse_date,
    parse_datetime,
    require_aware,
    require_ordered,
    stored_datetime,
)
from veinline.validation import (
    parse_enum,
    require_float_range,
    require_identifier,
    require_int_range,
    require_text,
    validate_page,
)


def test_require_text_strips_and_refuses_blank() -> None:
    assert require_text("  nurse-1 ", "actor") == "nurse-1"
    with raises_code("blank_actor"):
        require_text("   ", "actor")


def test_require_identifier_accepts_labels_and_refuses_punctuation() -> None:
    assert require_identifier(" DON-2026_001 ", "donation_id") == "DON-2026_001"
    for bad in ("", "-leading", "has space", "semi;colon", "x" * 65):
        with raises_code("invalid_donation_id"):
            require_identifier(bad, "donation_id")


def test_parse_enum_normalises_separators() -> None:
    assert parse_enum(ComponentType, "Red-Cells", field="component_type") is ComponentType.RED_CELLS
    assert parse_enum(ComponentType, " plasma ", field="component_type") is ComponentType.PLASMA
    with raises_code("unknown_component_type"):
        parse_enum(ComponentType, "serum", field="component_type")


def test_numeric_ranges_refuse_outside_and_nan() -> None:
    assert require_int_range(450, "volume_ml", minimum=1, maximum=1000) == 450
    with raises_code("volume_ml_out_of_range"):
        require_int_range(0, "volume_ml", minimum=1, maximum=1000)
    with raises_code("celsius_out_of_range"):
        require_float_range(float("nan"), "celsius", minimum=-50.0, maximum=50.0)
    assert require_float_range(-30.5, "celsius", minimum=-50.0, maximum=50.0) == -30.5


def test_validate_page_bounds() -> None:
    assert validate_page(100, 0) == (100, 0)
    for limit, offset in ((0, 0), (1001, 0), (10, -1)):
        with raises_code("bad_page"):
            validate_page(limit, offset)


def test_parse_date_and_datetime_conventions() -> None:
    assert parse_date("2026-12-24", "on").isoformat() == "2026-12-24"
    with raises_code("bad_date"):
        parse_date("24/12/2026", "on")
    naive = parse_datetime("2026-12-24T09:30", "collected_at")
    assert naive == datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
    offset = parse_datetime("2026-12-24T11:30+02:00", "collected_at")
    assert offset == naive
    zulu = parse_datetime("2026-12-24T09:30:00Z", "collected_at")
    assert zulu == naive
    with raises_code("bad_datetime"):
        parse_datetime("next Tuesday", "collected_at")


def test_format_and_stored_round_trip_and_ordering() -> None:
    moment = datetime(2026, 12, 24, 9, 30, 5, tzinfo=timezone.utc)
    assert format_datetime(moment) == "2026-12-24T09:30:05+00:00"
    assert stored_datetime(format_datetime(moment)) == moment
    with raises_code("naive_datetime"):
        format_datetime(datetime(2026, 12, 24, 9, 30))
    require_ordered(
        moment,
        datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        start_field="starts_at",
        end_field="ends_at",
    )
    with raises_code("end_not_after_start"):
        require_ordered(moment, moment, start_field="starts_at", end_field="ends_at")


def test_missing_guard_raises_not_found_with_code() -> None:
    with raises_code("unit_not_found"):
        missing("unit U-9 not found", "unit_not_found")


def test_require_aware_refuses_naive_datetime() -> None:
    with raises_code("naive_datetime"):
        require_aware(datetime(2026, 12, 24, 9, 0))
    aware = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    assert require_aware(aware) is aware
