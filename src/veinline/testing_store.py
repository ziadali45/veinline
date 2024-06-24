"""Repository for laboratory results and panel status.

Recording a result, quarantining on the first result, and every
confirmed-positive side effect happen in one transaction with audit
rows. No results after release or discard; lookback retesting is a
separate workflow. Panel membership is implicit: no rows means not
started. Release lives in ``veinline.donation_release``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from veinline.blood import BloodGroup
from veinline.donation_rows import (
    DonationSnapshot,
    donation_snapshot,
    refuse_finished_donation,
    set_donation_status,
)
from veinline.errors import ConflictError, ValidationError
from veinline.positive_results import discard_for_positive, record_antibody
from veinline.release_rules import ReleaseEvaluation, evaluate_release
from veinline.store import Store, require_actor
from veinline.test_algorithm import (
    Interpretation,
    InterpretationStatus,
    RecordedResult,
    interpret_test,
    validate_next,
)
from veinline.testing import OPTIONAL_TESTS, Result, Stage, TestCategory, TestCode, required_panel
from veinline.timeutil import format_datetime, stored_datetime


@dataclass(frozen=True)
class ResultRow:
    result_id: str
    test_code: TestCode
    recorded: RecordedResult
    performed_at: datetime
    performed_by: str
    notes: str


@dataclass(frozen=True)
class PanelStatus:
    donation: DonationSnapshot
    interpretations: tuple[Interpretation, ...]
    evaluation: ReleaseEvaluation
    results: tuple[ResultRow, ...]


@dataclass(frozen=True)
class RecordOutcome:
    result_id: str
    interpretation: Interpretation
    donation_status: str
    units_discarded: tuple[str, ...] = ()
    lookback_case_ids: tuple[str, ...] = ()
    donor_permanently_deferred: bool = False
    antibody_specificity: str = ""
    antibody_recorded: bool = False


class TestingStore:
    """Laboratory testing repository over a shared ``Store``."""

    __test__ = False  # not a pytest test class

    def __init__(self, store: Store) -> None:
        self._store = store

    def _results(self, donation_id: str) -> tuple[ResultRow, ...]:
        sql = "SELECT * FROM test_results WHERE donation_id = ? ORDER BY rowid"
        return tuple(_result_from_row(row) for row in self._store.query(sql, (donation_id,)))

    def panel_status(self, donation_id: str) -> PanelStatus:
        return self._panel(donation_snapshot(self._store, donation_id))

    def _panel(self, donation: DonationSnapshot) -> PanelStatus:
        results = self._results(donation.donation_id)
        histories: dict[TestCode, list[RecordedResult]] = {}
        for row in results:
            histories.setdefault(row.test_code, []).append(row.recorded)
        codes = list(required_panel(donation.donation_type))
        codes.extend(code for code in OPTIONAL_TESTS if code in histories)
        interpretations = tuple(interpret_test(c, tuple(histories.get(c, ()))) for c in codes)
        evaluation = evaluate_release(
            donation_status=donation.status,
            donation_type=donation.donation_type,
            interpretations={item.test_code: item for item in interpretations},
        )
        return PanelStatus(donation, interpretations, evaluation, results)

    def quarantine_donation(self, donation_id: str, *, actor: str) -> str:
        """Move a collected donation into quarantine explicitly."""
        actor = require_actor(actor)
        with self._store.transaction():
            donation = donation_snapshot(self._store, donation_id)
            refuse_finished_donation(donation)
            if donation.status == "quarantined":
                message = f"donation {donation_id} is already quarantined"
                raise ConflictError(message, code="already_quarantined")
            set_donation_status(self._store, donation_id, "quarantined")
            self._store.audit(actor, "donation.quarantined", "donation", donation_id, "manual")
            return "quarantined"

    def record_result(
        self,
        donation_id: str,
        test_code: TestCode,
        stage: Stage,
        result: Result,
        *,
        actor: str,
        performed_at: datetime,
        confirmed_group: BloodGroup | None = None,
        detail: str = "",
        notes: str = "",
    ) -> RecordOutcome:
        actor = require_actor(actor)
        format_datetime(performed_at)  # refuses naive timestamps loudly
        with self._store.transaction():
            donation = donation_snapshot(self._store, donation_id)
            refuse_finished_donation(donation)
            if performed_at < donation.collected_at:
                raise ValidationError(
                    "test performed before collection", code="result_before_collection"
                )
            rows = [row for row in self._results(donation_id) if row.test_code is test_code]
            if rows and performed_at < rows[-1].performed_at:
                message = f"{test_code.value} results must be recorded in performed order"
                raise ValidationError(message, code="result_out_of_order")
            interpretation = validate_next(
                test_code,
                tuple(row.recorded for row in rows),
                stage,
                result,
                confirmed_group=confirmed_group,
                detail=detail.strip(),
                labelled_group=donation.blood_group,
            )
            result_id = self._insert_result(
                donation,
                code=test_code,
                stage=stage,
                result=result,
                by=actor,
                at=performed_at,
                group=confirmed_group,
                detail=detail.strip(),
                notes=notes.strip(),
            )
            status = self._quarantine_on_first_result(donation, actor)
            return self._apply_side_effects(
                donation,
                code=test_code,
                interpreted=interpretation,
                result_id=result_id,
                status=status,
                by=actor,
                at=performed_at,
            )

    def _insert_result(
        self,
        donation: DonationSnapshot,
        *,
        code: TestCode,
        stage: Stage,
        result: Result,
        by: str,
        at: datetime,
        group: BloodGroup | None,
        detail: str,
        notes: str,
    ) -> str:
        result_id = f"TR-{uuid4().hex}"
        self._store.execute(
            "INSERT INTO test_results (result_id, donation_id, test_code, stage, result,"
            " confirmed_group, detail, performed_at, performed_by, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                result_id,
                donation.donation_id,
                code.value,
                stage.value,
                result.value,
                group.value if group else None,
                detail,
                format_datetime(at),
                by,
                notes,
            ),
        )
        detail_text = f"{code.value} {stage.value} {result.value} result_id={result_id}"
        self._store.audit(by, "test.result_recorded", "donation", donation.donation_id, detail_text)
        return result_id

    def _quarantine_on_first_result(self, donation: DonationSnapshot, by: str) -> str:
        # Testing starts only once the donation is held from issue, so
        # the first recorded result quarantines a collected donation.
        if donation.status != "collected":
            return donation.status
        set_donation_status(self._store, donation.donation_id, "quarantined")
        self._store.audit(
            by, "donation.quarantined", "donation", donation.donation_id, "first_test_result"
        )
        return "quarantined"

    def _apply_side_effects(
        self,
        donation: DonationSnapshot,
        *,
        code: TestCode,
        interpreted: Interpretation,
        result_id: str,
        status: str,
        by: str,
        at: datetime,
    ) -> RecordOutcome:
        confirmed = interpreted.status is InterpretationStatus.CONFIRMED_POSITIVE
        if confirmed and code.category is TestCategory.INFECTIOUS:
            units, cases = discard_for_positive(self._store, donation, code, by, at)
            return RecordOutcome(result_id, interpreted, "discarded", units, cases, True)
        if confirmed and code.category is TestCategory.ANTIBODY:
            recorded = record_antibody(self._store, donation, interpreted.specificity, by, at)
            return RecordOutcome(
                result_id,
                interpreted,
                status,
                antibody_specificity=interpreted.specificity,
                antibody_recorded=recorded,
            )
        return RecordOutcome(result_id, interpreted, status)


def _result_from_row(row: sqlite3.Row) -> ResultRow:
    group = row["confirmed_group"]
    recorded = RecordedResult(
        Stage.parse(str(row["stage"])),
        Result.parse(str(row["result"])),
        BloodGroup.parse(str(group)) if group is not None else None,
        str(row["detail"]),
    )
    return ResultRow(
        str(row["result_id"]),
        TestCode.parse(str(row["test_code"])),
        recorded,
        stored_datetime(str(row["performed_at"])),
        str(row["performed_by"]),
        str(row["notes"]),
    )
