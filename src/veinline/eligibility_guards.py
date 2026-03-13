"""Input guards shared by the advanced-eligibility areas.

Catalogue codes are spelled forgivingly and unknown codes refuse the
same way in every area; anchor dates may not lie in the future.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import TypeVar

from veinline.failures import reject

EntryT = TypeVar("EntryT")


def clean_code(text: str) -> str:
    """Catalogue code spelling: case, dashes, and spaces forgiven."""
    return text.strip().lower().replace("-", "_").replace(" ", "_")


def catalogue_entry(index: Mapping[str, EntryT], code: str, label: str,
                    error_code: str) -> EntryT:
    """One catalogue entry by forgiving code; unknown codes refuse."""
    entry = index.get(clean_code(code))
    if entry is None:
        valid = ", ".join(sorted(index))
        reject(f"unknown {label} {code!r}; expected one of {valid}", error_code)
    return entry


def require_not_future(anchor: date | None, on: date, field: str) -> None:
    if anchor is not None and anchor > on:
        reject(f"{field} {anchor} is after the assessment date {on}",
               "eligibility_date_in_future")
