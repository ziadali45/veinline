"""The finding vocabulary every advanced-eligibility area speaks.

Medication, travel, screening, cardio, and the questionnaire each
produce ``AdvFinding`` values; the decision in ``eligibility_adv``
judges them together. One shape here keeps the areas independent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from veinline.validation import ParseableEnum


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


def collect_dated(findings: list[AdvFinding], code: str, category: str,
                  anchor: date, days: int, *, on: date, detail: str) -> None:
    """Append the dated finding when its window still bars donation."""
    finding = dated_finding(code, category, anchor, days, on, detail=detail)
    if finding is not None:
        findings.append(finding)


def collect_open(findings: list[AdvFinding], code: str, category: str,
                 detail: str) -> None:
    """Append a finding with no honest eligible date yet; review instead."""
    findings.append(AdvFinding(code, category, FindingKind.OPEN_ENDED, None, None, detail))
