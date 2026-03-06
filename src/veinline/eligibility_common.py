"""Shared finding shape and catalogue lookup for advanced eligibility.

Every eligibility area (medication, travel, screening, cardio, the
questionnaire) speaks in one finding type and refuses unknown
catalogue codes the same way; that vocabulary lives here so the area
modules and the decision module in ``eligibility_adv`` share it
without importing each other.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TypeVar

from veinline.failures import reject
from veinline.validation import ParseableEnum

EntryT = TypeVar("EntryT")


class FindingKind(ParseableEnum):
    TEMPORARY = "temporary"
    PERMANENT = "permanent"
    OPEN_ENDED = "open_ended"


@dataclass(frozen=True)
class AdvFinding:
    """One triggered rule: what bars donation, and until when.

    ``eligible_on`` is None for permanent and open-ended findings;
    ``kind`` tells those apart. ``anchor_on`` is the date the window
    ran from, None when there is no such date (still taking a drug,
    currently pregnant, a blood-pressure reading today).
    """

    code: str
    category: str
    kind: FindingKind
    anchor_on: date | None
    eligible_on: date | None
    detail: str


def dated_finding(code: str, category: str, anchor: date, days: int, on: date,
                  *, detail: str) -> AdvFinding | None:
    """A temporary finding, or None once its window has cleared."""
    eligible_on = anchor + timedelta(days=days)
    if on >= eligible_on:
        return None
    return AdvFinding(code, category, FindingKind.TEMPORARY, anchor, eligible_on, detail)


def require_not_future(anchor: date | None, on: date, field: str) -> None:
    if anchor is not None and anchor > on:
        reject(f"{field} {anchor} is after the assessment date {on}",
               "eligibility_date_in_future")


def clean_code(text: str) -> str:
    """Catalogue code spelling: case, dashes, and spaces forgiven."""
    return text.strip().lower().replace("-", "_").replace(" ", "_")


def open_ended_finding(code: str, category: str, detail: str) -> AdvFinding:
    """A finding with no honest eligible date yet; review instead."""
    return AdvFinding(code, category, FindingKind.OPEN_ENDED, None, None, detail)


def collect_finding(findings: list[AdvFinding], finding: AdvFinding | None) -> None:
    """Append a dated finding when its window still bars donation."""
    if finding is not None:
        findings.append(finding)


def catalogue_entry(index: Mapping[str, EntryT], code: str, label: str,
                    error_code: str) -> EntryT:
    """One catalogue entry by forgiving code; unknown codes refuse."""
    entry = index.get(clean_code(code))
    if entry is None:
        valid = ", ".join(sorted(index))
        reject(f"unknown {label} {code!r}; expected one of {valid}", error_code)
    return entry
