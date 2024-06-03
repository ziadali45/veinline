from datetime import datetime, timezone
from enum import Enum

import pytest

from veinline.errors import ValidationError
from veinline.timeutil import (
    format_datetime,
    parse_date,
    parse_datetime,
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


class Colour(Enum):
    RED_CELLS = "red_cells"
    PLASMA = "plasma"


def test_require_text_strips_and_refuses_blank() -> None:
    assert require_text("  nurse-1 ", "actor") == "nurse-1"
    with pytest.raises(ValidationError) as caught:
        require_text("   ", "actor")
    assert caught.value.code == "blank_actor"
    assert caught.value.exit_status == 2


def test_require_identifier_accepts_labels_and_refuses_punctuation() -> None:
    assert require_identifier(" DON-2026_001 ", "donation_id") == "DON-2026_001"
    for bad in ("", "-leading", "has space", "semi;colon", "x" * 65):
        with pytest.raises(ValidationError) as caught:
            require_identifier(bad, "donation_id")
        assert caught.value.code == "invalid_donation_id"


def test_parse_enum_normalises_separators() -> None:
    assert parse_enum(Colour, "Red-Cells", field="component_type") is Colour.RED_CELLS
    assert parse_enum(Colour, " plasma ", field="component_type") is Colour.PLASMA
    with pytest.raises(ValidationError) as caught:
        parse_enum(Colour, "serum", field="component_type")
    assert caught.value.code == "unknown_component_type"


def test_numeric_ranges_refuse_outside_and_nan() -> None:
    assert require_int_range(450, "volume_ml", minimum=1, maximum=1000) == 450
    with pytest.raises(ValidationError) as caught:
        require_int_range(0, "volume_ml", minimum=1, maximum=1000)
    assert caught.value.code == "volume_ml_out_of_range"
    with pytest.raises(ValidationError):
        require_float_range(float("nan"), "celsius", minimum=-50.0, maximum=50.0)
    assert require_float_range(-30.5, "celsius", minimum=-50.0, maximum=50.0) == -30.5


def test_validate_page_bounds() -> None:
    assert validate_page(100, 0) == (100, 0)
    for limit, offset in ((0, 0), (1001, 0), (10, -1)):
        with pytest.raises(ValidationError) as caught:
            validate_page(limit, offset)
        assert caught.value.code == "bad_page"


def test_parse_date_and_datetime_conventions() -> None:
    assert parse_date("2026-12-24", "on").isoformat() == "2026-12-24"
    with pytest.raises(ValidationError) as caught:
        parse_date("24/12/2026", "on")
    assert caught.value.code == "bad_date"
    naive = parse_datetime("2026-12-24T09:30", "collected_at")
    assert naive == datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
    offset = parse_datetime("2026-12-24T11:30+02:00", "collected_at")
    assert offset == naive
    zulu = parse_datetime("2026-12-24T09:30:00Z", "collected_at")
    assert zulu == naive
    with pytest.raises(ValidationError) as caught:
        parse_datetime("next Tuesday", "collected_at")
    assert caught.value.code == "bad_datetime"


def test_format_and_stored_round_trip_and_ordering() -> None:
    moment = datetime(2026, 12, 24, 9, 30, 5, tzinfo=timezone.utc)
    assert format_datetime(moment) == "2026-12-24T09:30:05+00:00"
    assert stored_datetime(format_datetime(moment)) == moment
    with pytest.raises(ValidationError) as caught:
        format_datetime(datetime(2026, 12, 24, 9, 30))
    assert caught.value.code == "naive_datetime"
    require_ordered(
        moment,
        datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        start_field="starts_at",
        end_field="ends_at",
    )
    with pytest.raises(ValidationError) as caught:
        require_ordered(moment, moment, start_field="starts_at", end_field="ends_at")
    assert caught.value.code == "end_not_after_start"
