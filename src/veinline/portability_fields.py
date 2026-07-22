"""Strict JSON-line import field readers.

Split from veinline.portability, which keeps export/import
orchestration and record builders."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import NoReturn, TypeVar, cast

from veinline.failures import reject
from veinline.validation import ParseableEnum


def _invalid(line_number: int, message: str) -> NoReturn:
    reject(f"line {line_number}: {message}", "import_invalid")


def _exact_keys(record: dict[str, object], expected: set[str], line_number: int) -> None:
    if set(record) != expected:
        missing = sorted(expected - set(record))
        unknown = sorted(set(record) - expected)
        _invalid(line_number, f"record fields mismatch (missing {missing}, unknown {unknown})")


def _field(record: dict[str, object], name: str, line_number: int) -> object:
    if name not in record:
        _invalid(line_number, f"missing field {name}")
    return record[name]


def _checked_field(
    record: dict[str, object], name: str, line_number: int,
    accept: Callable[[object], bool], label: str,
) -> object:
    """One record field, strictly of the expected JSON type.

    Booleans are not integers here: JSON ``true`` for a capacity is
    a type error, not the number 1, so numeric checks exclude bool.
    """
    value = _field(record, name, line_number)
    if not accept(value):
        _invalid(line_number, f"field {name} must be {label}")
    return value


def _text_field(record: dict[str, object], name: str, line_number: int) -> str:
    return str(_checked_field(record, name, line_number,
                              lambda value: isinstance(value, str), "a string"))


def _text_fields(
    record: dict[str, object], line_number: int, *names: str
) -> list[str]:
    return [_text_field(record, name, line_number) for name in names]


def _bool_field(record: dict[str, object], name: str, line_number: int) -> bool:
    return bool(_checked_field(record, name, line_number,
                               lambda value: isinstance(value, bool), "a boolean"))


def _int_field(record: dict[str, object], name: str, line_number: int) -> int:
    checked = _checked_field(
        record, name, line_number,
        lambda value: isinstance(value, int) and not isinstance(value, bool), "an integer")
    return cast(int, checked)


def _number_field(record: dict[str, object], name: str, line_number: int) -> float:
    checked = _checked_field(
        record, name, line_number,
        lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
        "a number")
    return float(cast(float, checked))


FieldT = TypeVar("FieldT")


def _optional_field(
    record: dict[str, object], name: str, line_number: int,
    parse: Callable[[dict[str, object], str, int], FieldT],
) -> FieldT | None:
    if _field(record, name, line_number) is None:
        return None
    return parse(record, name, line_number)


def _date_field(record: dict[str, object], name: str, line_number: int) -> date:
    text = _text_field(record, name, line_number)
    try:
        return date.fromisoformat(text)
    except ValueError:
        _invalid(line_number, f"field {name} is not an ISO date: {text!r}")



EnumT = TypeVar("EnumT", bound=ParseableEnum)


def _enum_field(
    record: dict[str, object], name: str, enum_type: type[EnumT], line_number: int
) -> EnumT:
    return enum_type.parse(_text_field(record, name, line_number))


