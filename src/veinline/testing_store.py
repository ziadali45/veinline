"""Repository for laboratory results and panel status.

Recording a result, quarantining on the first result, and every
confirmed-positive side effect happen in one transaction with audit
rows. No results after release or discard; lookback retesting is a
separate workflow. Panel membership is implicit: no rows means not
started. Release lives in ``veinline.donation_release``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import uuid4

from veinline.blood import BloodGroup
from veinline.donation_rows import (
    DonationSnapshot,
    donation_snapshot,
    refuse_finished_donation,
    set_donation_status,
)
from veinline.failures import block, reject
from veinline.lab_qc_store import LabQcStore
from veinline.positive_results import discard_for_positive, record_antibody
from veinline.records import from_row
from veinline.release_rules import BlockingReason, ReleaseEvaluation, evaluate_release
from veinline.repository import Repository
from veinline.test_algorithm import (
    Interpretation,
    InterpretationStatus,
    RecordedResult,
    interpret_test,
    validate_next,
)
from veinline.testing import OPTIONAL_TESTS, Result, Stage, TestCategory, TestCode, required_panel
from veinline.timeutil import format_datetime, utc_now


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


class TestingStore(Repository):
    """Laboratory testing repository over a shared ``Store``."""

    __test__ = False  # not a pytest test class

    def _results(self, donation_id: str) -> tuple[ResultRow, ...]:
        result_rows = self._query(
            "SELECT * FROM test_results WHERE donation_id = ? ORDER BY rowid", (donation_id,))
        return tuple(from_row(ResultRow, result_row) for result_row in result_rows)

    def panel_status(self, donation_id: str) -> PanelStatus:
        return self._panel(donation_snapshot(self._store, donation_id))

    def _panel(self, donation: DonationSnapshot) -> PanelStatus:
        results = self._results(donation.donation_id)
        histories: dict[TestCode, list[RecordedResult]] = {}
        for result_entry in results:
            histories.setdefault(result_entry.test_code, []).append(result_entry.recorded)
        panel_codes = list(required_panel(donation.donation_type))
        panel_codes.extend(code for code in OPTIONAL_TESTS if code in histories)
        interpretations = tuple(interpret_test(panel_code, tuple(histories.get(panel_code, ())))
                                for panel_code in panel_codes)
        evaluation = evaluate_release(
            donation_status=donation.status, donation_type=donation.donation_type,
            interpretations={item.test_code: item for item in interpretations})
        return PanelStatus(donation, interpretations,
                           self._with_qc_guard(donation, panel_codes, evaluation), results)

    def _with_qc_guard(self, donation: DonationSnapshot, panel_codes: list[TestCode],
                       evaluation: ReleaseEvaluation) -> ReleaseEvaluation:
        """Fold rejected laboratory QC into the release decision.

        Results recorded while a test's QC is rejected stay recorded
        (they are evidence, and the panel shows them), but the
        donation cannot release until that test's current QC level
        accepts again or a replacement lot supersedes it. A QC
        warning does not block, and a test with no QC configured
        behaves exactly as before QC existed. Finished donations
        keep their settled evaluation untouched.
        """
        if donation.status in ("released", "discarded"):
            return evaluation
        blocked = LabQcStore(self._store).blocking_levels(panel_codes, on=utc_now().date())
        if not blocked:
            return evaluation
        reasons = tuple(
            BlockingReason(
                "qc_rejected", level.test_code,
                f"{level.test_code.value} QC is rejected at {level.level.value} level "
                f"(lot {level.lot.lot_id if level.lot else '-'}, rules "
                f"{','.join(level.evaluation.rules) if level.evaluation else '-'})")
            for level in blocked)
        return replace(evaluation, releasable=False,
                       blocking=(*evaluation.blocking, *reasons))

    def quarantine_donation(self, donation_id: str, *, actor: str) -> str:
        """Move a collected donation into quarantine explicitly."""
        with self._write(actor) as quarantiner:
            donation = donation_snapshot(self._store, donation_id)
            refuse_finished_donation(donation)
            if donation.status == "quarantined":
                block(f"donation {donation_id} is already quarantined", "already_quarantined")
            set_donation_status(self._store, donation_id, "quarantined")
            self._audit(quarantiner, "donation.quarantined", "donation", donation_id, "manual")
            return "quarantined"

    def record_result(self, donation_id: str, test_code: TestCode, stage: Stage,
                      result: Result, *, actor: str, performed_at: datetime,
                      confirmed_group: BloodGroup | None = None, detail: str = "",
                      notes: str = "") -> RecordOutcome:
        format_datetime(performed_at)  # refuses naive timestamps loudly
        with self._write(actor) as recorder:
            donation = donation_snapshot(self._store, donation_id)
            refuse_finished_donation(donation)
            if performed_at < donation.collected_at:
                reject("test performed before collection", "result_before_collection")
            code_results = [entry_row for entry_row in self._results(donation_id)
                            if entry_row.test_code is test_code]
            if code_results and performed_at < code_results[-1].performed_at:
                reject(f"{test_code.value} results must be recorded in performed order",
                       "result_out_of_order")
            entry = RecordedResult(stage, result, confirmed_group, detail.strip())
            interpretation = validate_next(
                test_code, tuple(entry_row.recorded for entry_row in code_results), entry,
                labelled_group=donation.blood_group)
            result_id = self._insert_result(donation, code=test_code, entry=entry, by=recorder,
                                            at=performed_at, notes=notes.strip())
            status = self._quarantine_on_first_result(donation, recorder)
            return self._apply_side_effects(donation, code=test_code, interpreted=interpretation,
                                            result_id=result_id, status=status, by=recorder,
                                            at=performed_at)

    def _insert_result(self, donation: DonationSnapshot, *, code: TestCode,
                       entry: RecordedResult, by: str, at: datetime, notes: str) -> str:
        result_id = f"TR-{uuid4().hex}"
        self._execute(
            "INSERT INTO test_results (result_id, donation_id, test_code, stage, result,"
            " confirmed_group, detail, performed_at, performed_by, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (result_id, donation.donation_id, code.value, entry.stage.value, entry.result.value,
             entry.confirmed_group.value if entry.confirmed_group else None, entry.detail,
             format_datetime(at), by, notes))
        detail_text = f"{code.value} {entry.stage.value} {entry.result.value} id={result_id}"
        self._audit(by, "test.result_recorded", "donation", donation.donation_id, detail_text)
        return result_id

    def _quarantine_on_first_result(self, donation: DonationSnapshot, by: str) -> str:
        # Testing starts only once the donation is held from issue, so
        # the first recorded result quarantines a collected donation.
        if donation.status != "collected":
            return donation.status
        set_donation_status(self._store, donation.donation_id, "quarantined")
        self._audit(by, "donation.quarantined", "donation", donation.donation_id,
                    "first_test_result")
        return "quarantined"

    def _apply_side_effects(self, donation: DonationSnapshot, *, code: TestCode,
                            interpreted: Interpretation, result_id: str, status: str,
                            by: str, at: datetime) -> RecordOutcome:
        confirmed = interpreted.status is InterpretationStatus.CONFIRMED_POSITIVE
        if confirmed and code.category is TestCategory.INFECTIOUS:
            units, cases = discard_for_positive(self._store, donation, code, by, at)
            return RecordOutcome(result_id, interpreted, "discarded", units, cases, True)
        if confirmed and code.category is TestCategory.ANTIBODY:
            recorded = record_antibody(self._store, donation, interpreted.specificity, by, at)
            return RecordOutcome(result_id, interpreted, status,
                                 antibody_specificity=interpreted.specificity,
                                 antibody_recorded=recorded)
        return RecordOutcome(result_id, interpreted, status)
