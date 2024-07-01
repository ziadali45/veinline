"""Donation bag labels with a check character pair.

A label is ``<donation_id>-<check>`` where ``check`` is two characters
from ``0-9A-Z`` encoding a rolling weighted sum of the identifier
modulo 1296 (36 squared): start at 0, for each character take
``h = (h * 31 + value + 1) mod 1296`` with values 0-9 for digits,
10-35 for A-Z, 36-61 for a-z, 62 for ``-`` and 63 for ``_``. The
multiplier 31 is coprime with 1296, so any single-character
substitution changes the check; the positional weighting also catches
adjacent transpositions in practice. This is a transcription guard for
operators copying labels by hand, not a security mechanism.
"""

from __future__ import annotations

from dataclasses import dataclass

from veinline.errors import ValidationError
from veinline.failures import block, reject
from veinline.validation import require_identifier

_CHECK_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_CHECK_MODULUS = 1296
_CHECK_MULTIPLIER = 31
_LABEL_SUFFIX_LENGTH = 3  # separator dash plus two check characters


def _character_value(character: str) -> int:
    if character.isdigit():
        return ord(character) - ord("0")
    if "A" <= character <= "Z":
        return ord(character) - ord("A") + 10
    if "a" <= character <= "z":
        return ord(character) - ord("a") + 36
    return 62 if character == "-" else 63


def label_check(donation_id: str) -> str:
    """The two check characters for a validated donation identifier."""
    identifier = require_identifier(donation_id, "donation_id")
    rolling = 0
    for character in identifier:
        rolling = (rolling * _CHECK_MULTIPLIER + _character_value(character) + 1) % _CHECK_MODULUS
    return _CHECK_ALPHABET[rolling // 36] + _CHECK_ALPHABET[rolling % 36]


def format_label(donation_id: str) -> str:
    identifier = require_identifier(donation_id, "donation_id")
    return f"{identifier}-{label_check(identifier)}"


@dataclass(frozen=True)
class ParsedLabel:
    donation_id: str
    check: str

    @property
    def is_valid(self) -> bool:
        return self.check == label_check(self.donation_id)


def parse_label(label: str) -> ParsedLabel:
    """Split a label into identifier and check, refusing malformed text.

    Malformed means the shape is wrong (no separator, check characters
    outside ``0-9A-Z``, or an identifier that is not a valid donation
    id); a well-formed label whose check does not match parses fine
    and reports ``is_valid`` False, so callers can tell a copying
    error (exit 1) from unusable input (exit 2).
    """
    cleaned = label.strip()
    if len(cleaned) <= _LABEL_SUFFIX_LENGTH or cleaned[-_LABEL_SUFFIX_LENGTH] != "-":
        reject(f"label {label!r} is not of the form <donation_id>-<check>", "malformed_label")
    identifier, check = cleaned[:-_LABEL_SUFFIX_LENGTH], cleaned[-2:]
    if any(character not in _CHECK_ALPHABET for character in check):
        reject(f"label {label!r} has check characters outside 0-9A-Z", "malformed_label")
    try:
        identifier = require_identifier(identifier, "donation_id")
    except ValidationError as exc:
        raise ValidationError(f"label {label!r} has no valid id", code="malformed_label") from exc
    return ParsedLabel(donation_id=identifier, check=check)


def verify_label(label: str) -> bool:
    """True when the label is well-formed and its check matches."""
    return parse_label(label).is_valid


def require_valid_label(label: str) -> ParsedLabel:
    """Parse and refuse a corrupted label with a stable conflict code."""
    parsed = parse_label(label)
    if not parsed.is_valid:
        block(
            f"label {label!r} fails its check; expected {format_label(parsed.donation_id)}",
            "label_check_mismatch",
        )
    return parsed
