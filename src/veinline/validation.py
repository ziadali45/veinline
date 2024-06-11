"""Shared input validation with stable error codes.

Every helper fails loudly with a typed ``ValidationError``; nothing is
clamped, defaulted, or silently corrected. Domain modules compose
these instead of re-implementing the same checks, so a rule (for
example what counts as a blank identifier) has exactly one home.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import TypeVar

from veinline.errors import ValidationError

EnumT = TypeVar("EnumT", bound=Enum)

# Identifiers are operator-chosen labels printed on bags and forms:
# letters, digits, dashes, and underscores, starting alphanumeric.
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

MAX_PAGE_LIMIT = 1000


def require_text(value: str, field: str, *, code: str | None = None) -> str:
    """Return ``value`` stripped, refusing blank text."""
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be blank", code=code or f"blank_{field}")
    return cleaned


def require_identifier(value: str, field: str) -> str:
    """Return a validated identifier, refusing blanks and punctuation."""
    cleaned = value.strip()
    if not IDENTIFIER_PATTERN.match(cleaned):
        raise ValidationError(
            f"{field} {value!r} is not a valid identifier"
            " (letters, digits, dashes, underscores; max 64 characters)",
            code=f"invalid_{field}",
        )
    return cleaned


def parse_enum(enum_type: type[EnumT], text: str, *, field: str) -> EnumT:
    """Parse an enum by value, accepting dashes/spaces for underscores."""
    normalised = text.strip().lower().replace("-", "_").replace(" ", "_")
    for member in enum_type:
        # Member values are normalised the same way, so values that
        # legitimately contain a dash (blood groups such as "O-")
        # still match their own spelling.
        if str(member.value).lower().replace("-", "_") == normalised:
            return member
    valid = ", ".join(str(member.value) for member in enum_type)
    raise ValidationError(
        f"unknown {field} {text!r}; expected one of {valid}", code=f"unknown_{field}"
    )


def _require_range(value: float, field: str, minimum: float, maximum: float) -> None:
    # NaN fails both comparisons, so it is refused here rather than
    # slipping through as a stored measurement.
    if not minimum <= value <= maximum:
        raise ValidationError(
            f"{field} {value} is outside the accepted range {minimum}..{maximum}",
            code=f"{field}_out_of_range",
        )


def require_int_range(value: int, field: str, *, minimum: int, maximum: int) -> int:
    _require_range(value, field, minimum, maximum)
    return value


def require_float_range(value: float, field: str, *, minimum: float, maximum: float) -> float:
    _require_range(value, field, minimum, maximum)
    return value


def validate_page(limit: int, offset: int) -> tuple[int, int]:
    """Validate list paging; oversized pages are refused, not trimmed."""
    if limit < 1 or limit > MAX_PAGE_LIMIT or offset < 0:
        raise ValidationError(
            f"limit must be 1..{MAX_PAGE_LIMIT} and offset non-negative", code="bad_page"
        )
    return limit, offset
