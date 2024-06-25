"""Read-only testing queries: donor antibodies and summary counts.

Counts are grouped in SQL, never by loading result rows into Python.
A confirmed positive is counted per donation from its reactive
confirmatory result; the algorithm allows at most one decisive
confirmatory per infectious marker, so that count is exact.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime

from veinline.errors import ValidationError
from veinline.store import Store
from veinline.testing import TestCategory, TestCode
from veinline.timeutil import format_datetime


@dataclass(frozen=True)
class DonorAntibody:
    donor_id: str
    specificity: str
    identified_on: date
    notes: str


@dataclass(frozen=True)
class ResultCount:
    test_code: TestCode
    stage: str
    result: str
    count: int


@dataclass(frozen=True)
class MarkerCount:
    test_code: TestCode
    donations: int


@dataclass(frozen=True)
class LookbackCount:
    status: str
    test_code: TestCode
    count: int


@dataclass(frozen=True)
class TestingSummary:
    results: tuple[ResultCount, ...]
    confirmed_positives: tuple[MarkerCount, ...]
    lookbacks: tuple[LookbackCount, ...]
    open_lookbacks: int
    total_results: int


def donor_antibodies(store: Store, donor_id: str) -> tuple[DonorAntibody, ...]:
    store.get_donor(donor_id)
    rows = store.query(
        "SELECT donor_id, specificity, identified_on, notes FROM donor_antibodies"
        " WHERE donor_id = ? ORDER BY specificity",
        (donor_id,),
    )
    return tuple(
        DonorAntibody(
            str(row["donor_id"]),
            str(row["specificity"]),
            date.fromisoformat(str(row["identified_on"])),
            str(row["notes"]),
        )
        for row in rows
    )


def testing_summary(
    store: Store, *, performed_from: datetime | None = None, performed_to: datetime | None = None
) -> TestingSummary:
    """Grouped counts, optionally bounded by performed/created time.

    The range is half-open, ``[from, to)``, applied to result
    ``performed_at`` and to lookback ``created_at`` alike, so adjacent
    reporting periods never double-count a boundary row.
    """
    if performed_from is not None and performed_to is not None and performed_to <= performed_from:
        raise ValidationError("summary range end must be after its start", code="bad_summary_range")
    start = format_datetime(performed_from) if performed_from else None
    end = format_datetime(performed_to) if performed_to else None
    result_rows = store.query(
        "SELECT test_code, stage, result, COUNT(*) AS n FROM test_results"
        " WHERE (? IS NULL OR performed_at >= ?) AND (? IS NULL OR performed_at < ?)"
        " GROUP BY test_code, stage, result ORDER BY test_code, stage, result",
        (start, start, end, end),
    )
    infectious = [code.value for code in TestCode if code.category is TestCategory.INFECTIOUS]
    # IN-list through a bound JSON array, per the repository convention.
    positive_rows = store.query(
        "SELECT test_code, COUNT(DISTINCT donation_id) AS n FROM test_results"
        " WHERE stage = 'confirmatory' AND result = 'reactive'"
        " AND test_code IN (SELECT value FROM json_each(?))"
        " AND (? IS NULL OR performed_at >= ?) AND (? IS NULL OR performed_at < ?)"
        " GROUP BY test_code ORDER BY test_code",
        (json.dumps(infectious), start, start, end, end),
    )
    lookback_rows = store.query(
        "SELECT status, test_code, COUNT(*) AS n FROM lookback_cases"
        " WHERE (? IS NULL OR created_at >= ?) AND (? IS NULL OR created_at < ?)"
        " GROUP BY status, test_code ORDER BY status, test_code",
        (start, start, end, end),
    )
    results = tuple(
        ResultCount(
            TestCode.parse(str(row["test_code"])),
            str(row["stage"]),
            str(row["result"]),
            int(row["n"]),
        )
        for row in result_rows
    )
    lookbacks = tuple(
        LookbackCount(str(row["status"]), TestCode.parse(str(row["test_code"])), int(row["n"]))
        for row in lookback_rows
    )
    positives = tuple(
        MarkerCount(TestCode.parse(str(r["test_code"])), int(r["n"])) for r in positive_rows
    )
    return TestingSummary(
        results,
        positives,
        lookbacks,
        sum(item.count for item in lookbacks if item.status == "open"),
        sum(item.count for item in results),
    )
