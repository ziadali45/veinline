"""Date and time parsing with one explicit convention.

Stored timestamps are ISO-8601 in UTC. Input may carry any UTC offset
and is converted; input with no offset is read as UTC, which is stated
in the CLI help rather than guessed per call site. Dates are ISO
calendar dates. Anything else fails with a stable error code instead
of being reinterpreted.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timezone

from veinline.errors import ValidationError
from veinline.failures import reject


def age_on(date_of_birth: date, day: date) -> int:
    """Whole years of age on ``day``; the birthday itself counts."""
    years = day.year - date_of_birth.year
    if (day.month, day.day) < (date_of_birth.month, date_of_birth.day):
        years -= 1
    return years


def add_months(day: date, months: int) -> date:
    """``day`` shifted whole calendar months, clamped at month end.

    Computed from the original date in one step, so 31 Jan plus
    two months is 31 Mar, not the clamped-February drift to 28 Mar.
    """
    if months < 0:
        reject("months to add must not be negative", "invalid_months")
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_date(text: str, field: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise ValidationError(
            f"{field} must be an ISO date (YYYY-MM-DD), got {text!r}", code="bad_date"
        ) from exc


def parse_date_or_none(text: str | None, field: str) -> date | None:
    """Parse an optional date flag; absent stays absent."""
    return parse_date(text, field) if text else None


def parse_datetime_or_none(text: str | None, field: str) -> datetime | None:
    """Parse an optional datetime flag; absent stays absent."""
    return parse_datetime(text, field) if text else None


def parse_datetime(text: str, field: str) -> datetime:
    """Parse an ISO datetime, returning an aware UTC datetime."""
    cleaned = text.strip()
    # datetime.fromisoformat before 3.11 rejects the trailing Z that
    # operators copy from other systems; normalise it explicitly.
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(
            f"{field} must be an ISO datetime (YYYY-MM-DDTHH:MM), got {text!r}",
            code="bad_datetime",
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_datetime(moment: datetime) -> str:
    """Render an aware datetime as stored ISO-8601 UTC text."""
    require_aware(moment, message="cannot store a naive datetime")
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def stored_datetime(text: str) -> datetime:
    """Read back a timestamp this application stored."""
    return parse_datetime(text, "stored timestamp")


def elapsed_minutes(start: datetime, end: datetime) -> int:
    """Whole minutes from ``start`` to ``end``, truncating seconds.

    Negative spans truncate toward zero before the floor division,
    matching the arithmetic callers used inline before this helper.
    """
    return int((end - start).total_seconds()) // 60


def require_ordered(start: datetime, end: datetime, *, start_field: str, end_field: str) -> None:
    if end <= start:
        reject(f"{end_field} must be after {start_field}", "end_not_after_start")


_AWARE_MESSAGE = "timestamps must carry a timezone"


def require_aware(moment: datetime, *, message: str = _AWARE_MESSAGE) -> datetime:
    """Refuse a naive datetime; domain instants always carry a zone.

    Callers with an established field-specific message pass it in;
    the ``naive_datetime`` code is the same either way.
    """
    if moment.tzinfo is None:
        reject(message, "naive_datetime")
    return moment


def require_all_aware(*instants: datetime, message: str = _AWARE_MESSAGE) -> None:
    """Refuse the first naive instant among several related ones."""
    for instant in instants:
        require_aware(instant, message=message)
