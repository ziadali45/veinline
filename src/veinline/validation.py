"""Shared input validation with stable error codes.

Every helper fails loudly with a typed ``ValidationError``; nothing is
clamped, defaulted, or silently corrected. Domain modules compose
these instead of re-implementing the same checks, so a rule (for
example what counts as a blank identifier) has exactly one home.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from enum import Enum
from fractions import Fraction
from typing import Protocol, TypeVar, cast

from veinline.errors import ValidationError
from veinline.failures import block, reject

EnumT = TypeVar("EnumT", bound=Enum)
ParseableT = TypeVar("ParseableT", bound="ParseableEnum")
StatusT = TypeVar("StatusT", bound=Enum)

# Identifiers are operator-chosen labels printed on bags and forms:
# letters, digits, dashes, and underscores, starting alphanumeric.
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

MAX_PAGE_LIMIT = 1000


def require_text(
    value: str, field: str, *, code: str | None = None, message: str | None = None
) -> str:
    """Return ``value`` stripped, refusing blank text."""
    cleaned = value.strip()
    if not cleaned:
        reject(message or f"{field} must not be blank", code or f"blank_{field}")
    return cleaned


def require_identifier(value: str, field: str) -> str:
    """Return a validated identifier, refusing blanks and punctuation."""
    cleaned = value.strip()
    if not IDENTIFIER_PATTERN.match(cleaned):
        message = f"{field} {value!r} is not a valid identifier (letters, digits, dashes,"
        raise ValidationError(f"{message} underscores; max 64 characters)", code=f"invalid_{field}")
    return cleaned


def require_optional_identifier(value: str | None, field: str) -> str | None:
    """Validate an identifier that may legitimately be absent."""
    return None if value is None else require_identifier(value, field)


RecordT = TypeVar("RecordT")

_FIELD_CLEANERS = (require_identifier, require_text, require_optional_identifier)


def cleaned_record(record: RecordT, **fields: object) -> RecordT:
    """Return ``record`` with its text fields normalised, in caller order.

    Each keyword names a field: a ``require_*`` cleaner is applied to
    the field's current value under its own name (the error-field
    convention every validator follows; ``(cleaner, "actor")`` spells
    the few fields whose error name differs), and any other value
    replaces the field as ``dataclasses.replace`` would. A ``notes``
    field is
    stripped unless the caller replaces it explicitly. Keywords keep
    the caller's order, so which refusal fires first is unchanged.
    """
    changes: dict[str, object] = {}
    for field, spec in fields.items():
        cleaner, error_field = spec, field
        if isinstance(spec, tuple) and spec and spec[0] in _FIELD_CLEANERS:
            cleaner, error_field = spec
        if cleaner in _FIELD_CLEANERS:
            apply = cast(Callable[[object, str], object], cleaner)
            changes[field] = apply(getattr(record, field), error_field)
        else:
            changes[field] = spec
    notes = getattr(record, "notes", None)
    if isinstance(notes, str) and "notes" not in fields:
        changes["notes"] = notes.strip()
    return replace(record, **changes)  # type: ignore[type-var]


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
    return reject(f"unknown {field} {text!r}; expected one of {valid}", f"unknown_{field}")


class ParseableEnum(Enum):
    """Enum whose ``parse`` reports ``unknown_<field>`` error codes.

    The field name is the class name in snake case (``OrderStatus``
    parses as ``order_status``); a class whose established field name
    differs overrides ``parse`` instead of using this base.
    """

    @classmethod
    def parse(cls: type[ParseableT], text: str) -> ParseableT:
        field = re.sub(r"(?<!^)(?=[A-Z])", "_", cls.__name__).lower()
        return parse_enum(cls, text, field=field)


def transition_refusal(
    current: StatusT, target: StatusT, transitions: Mapping[StatusT, frozenset[StatusT]],
    *, entity: str,
) -> str | None:
    """Stable refusal code for a status change, or None when allowed.

    Codes follow one convention: ``<entity>_status_unchanged`` for a
    no-op move and ``<entity>_transition_forbidden`` for a move the
    entity's transition table does not list.
    """
    if target is current:
        return f"{entity}_status_unchanged"
    if target not in transitions[current]:
        return f"{entity}_transition_forbidden"
    return None


def ensure_transition(
    current: StatusT, target: StatusT, transitions: Mapping[StatusT, frozenset[StatusT]],
    *, entity: str,
) -> None:
    """Refuse a status move the transition table does not list."""
    if target not in transitions[current]:
        block(
            f"{entity} cannot move from {current.value} to {target.value}",
            f"invalid_{entity}_transition",
        )


class Statused(Protocol[StatusT]):
    """A record carrying a status its transition table governs."""

    status: StatusT


def transitioned(record: RecordT, target: StatusT,
                 transitions: Mapping[StatusT, frozenset[StatusT]], *,
                 entity: str) -> RecordT:
    """``record`` moved to ``target``, refused if the table forbids it.

    The guard and the copy are one spelling: a transition method
    supplies only its table and entity name, so no area can check
    one table and then move by another route.
    """
    ensure_transition(cast(Statused[StatusT], record).status, target,
                      transitions, entity=entity)
    return replace(record, status=target)  # type: ignore[type-var]


def _require_range(
    value: float, field: str, minimum: float, maximum: float, *, message: str | None,
    code: str | None,
) -> None:
    # NaN fails both comparisons, so it is refused here rather than
    # slipping through as a stored measurement.
    if not minimum <= value <= maximum:
        reject(
            message or f"{field} {value} is outside the accepted range {minimum}..{maximum}",
            code or f"{field}_out_of_range",
        )


def require_int_range(
    value: int, field: str, *, minimum: int, maximum: int, message: str | None = None,
    code: str | None = None,
) -> int:
    _require_range(value, field, minimum, maximum, message=message, code=code)
    return value


def require_float_range(
    value: float, field: str, *, minimum: float, maximum: float, message: str | None = None,
    code: str | None = None,
) -> float:
    _require_range(value, field, minimum, maximum, message=message, code=code)
    return value


def require_exact_in_band(value: Fraction, field: str,
                          band: tuple[Fraction, Fraction]) -> Fraction:
    """Exact value inside ``band``; floats and clamping never enter."""
    if not isinstance(value, Fraction):
        reject(f"{field} must be an exact Fraction", f"{field}_not_exact")
    if not band[0] <= value <= band[1]:
        reject(f"{field} {value} is outside the recordable range "
               f"{band[0]} to {band[1]}", f"implausible_{field}")
    return value



def exact_rate(numerator: int, denominator: int) -> Fraction | None:
    """Exact fraction of counts; a zero denominator has no rate."""
    return Fraction(numerator, denominator) if denominator else None


def validate_page(limit: int, offset: int) -> tuple[int, int]:
    """Validate list paging; oversized pages are refused, not trimmed."""
    if limit < 1 or limit > MAX_PAGE_LIMIT or offset < 0:
        reject(f"limit must be 1..{MAX_PAGE_LIMIT} and offset non-negative", "bad_page")
    return limit, offset


def parse_weight_grams(text: str, *, minimum: int, maximum: int, outside: str) -> int:
    """Exact kilograms to whole grams within a service's weight range.

    More than gram precision is refused rather than rounded: a dose
    or exchange volume calculated from a silently rounded weight is
    wrong by exactly the amount nobody recorded.
    """
    try:
        kilograms = Decimal(text.strip())
    except InvalidOperation:
        reject(f"weight {text!r} is not a number of kilograms", "bad_weight")
    grams = kilograms * 1000
    if not kilograms.is_finite() or grams != grams.to_integral_value():
        reject(f"weight {text!r}kg is not a whole number of grams", "bad_weight")
    return require_int_range(int(grams), "weight_grams", minimum=minimum, maximum=maximum,
                             message=f"weight {text}kg outside {outside}")


def normalise_names(names: tuple[str, ...], allowed: frozenset[str], *, label: str,
                    unknown_code: str, duplicate_message: str, duplicate_code: str,
                    order: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """Validate case-sensitive names against a closed list.

    Names are never upper-cased into each other (``C`` and ``c`` are
    different antigens); only surrounding whitespace is stripped. An
    unknown or repeated name is a recording error with the caller's
    stable codes; ``order`` returns the names in reporting order
    instead of the order they were cited in.
    """
    cleaned = tuple(name.strip() for name in names)
    unknown = [name for name in cleaned if name not in allowed]
    if unknown:
        known = ", ".join(order if order is not None else sorted(allowed))
        reject(f"unknown {label}(s) {unknown}; expected from {known}", unknown_code)
    if len(set(cleaned)) != len(cleaned):
        reject(duplicate_message, duplicate_code)
    if order is None:
        return cleaned
    return tuple(name for name in order if name in cleaned)


def normalise_codes(codes: tuple[str, ...], allowed: frozenset[str],
                    noun: str) -> tuple[str, ...]:
    """Validate and de-duplicate codes against a closed set, in order.

    Closed code sets (evidence, risk factors, workup tests) share
    this: an unknown code is a recording error with a stable
    ``unknown_<noun>`` code, never silently dropped, and dashes or
    spaces in a cited code read as underscores.
    """
    seen: list[str] = []
    for code in codes:
        cleaned = code.strip().lower().replace("-", "_")
        if cleaned not in allowed:
            reject(f"unknown {noun} {code!r}", f"unknown_{noun.replace(' ', '_')}")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)
