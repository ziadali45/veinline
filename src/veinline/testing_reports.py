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

from veinline.failures import reject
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
            str(row["donor_id"]), str(row["specificity"]),
            date.fromisoformat(str(row["identified_on"])), str(row["notes"]),
        )
        for row in rows
    )


def _range_condition(column: str) -> str:
    """Half-open optional range on one timestamp column, bound twice per end."""
    return f"(? IS NULL OR {column} >= ?) AND (? IS NULL OR {column} < ?)"


def testing_summary(
    store: Store, *, performed_from: datetime | None = None, performed_to: datetime | None = None
) -> TestingSummary:
    """Grouped counts, optionally bounded by performed/created time.

    The range is half-open, ``[from, to)``, applied to result
    ``performed_at`` and to lookback ``created_at`` alike, so adjacent
    reporting periods never double-count a boundary row.
    """
    if performed_from is not None and performed_to is not None and performed_to <= performed_from:
        reject("summary range end must be after its start", "bad_summary_range")
    start = format_datetime(performed_from) if performed_from else None
    end = format_datetime(performed_to) if performed_to else None
    range_params = (start, start, end, end)
    result_rows = store.query(
        "SELECT test_code, stage, result, COUNT(*) AS n FROM test_results"
        f" WHERE {_range_condition('performed_at')}"
        " GROUP BY test_code, stage, result ORDER BY test_code, stage, result",
        range_params,
    )
    infectious = [code.value for code in TestCode if code.category is TestCategory.INFECTIOUS]
    # IN-list through a bound JSON array, per the repository convention.
    positive_rows = store.query(
        "SELECT test_code, COUNT(DISTINCT donation_id) AS n FROM test_results"
        " WHERE stage = 'confirmatory' AND result = 'reactive'"
        " AND test_code IN (SELECT value FROM json_each(?))"
        f" AND {_range_condition('performed_at')}"
        " GROUP BY test_code ORDER BY test_code",
        (json.dumps(infectious), *range_params),
    )
    lookback_rows = store.query(
        "SELECT status, test_code, COUNT(*) AS n FROM lookback_cases"
        f" WHERE {_range_condition('created_at')}"
        " GROUP BY status, test_code ORDER BY status, test_code",
        range_params,
    )
    results = tuple(
        ResultCount(
            TestCode.parse(str(row["test_code"])), str(row["stage"]),
            str(row["result"]), int(row["n"]),
        )
        for row in result_rows
    )
    lookbacks = tuple(
        LookbackCount(str(row["status"]), TestCode.parse(str(row["test_code"])), int(row["n"]))
        for row in lookback_rows
    )
    positives = tuple(
        MarkerCount(TestCode.parse(str(row["test_code"])), int(row["n"])) for row in positive_rows
    )
    return TestingSummary(
        results, positives, lookbacks,
        sum(item.count for item in lookbacks if item.status == "open"),
        sum(item.count for item in results),
    )
