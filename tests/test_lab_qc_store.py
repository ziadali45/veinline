"""Store: QC lots and runs, status semantics, chart windows, audit."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import ACTOR, TODAY, refused
from lab_qc_helpers import RUN_AT, make_qc_lot, run_moment, value_at_z
from testing_helpers import complete_panel_negative, panel_of, release, seeded_store
from veinline.lab_qc import QcLevel, QcVerdict
from veinline.lab_qc_store import LabQcStore, QcTestStatus
from veinline.store import Store
from veinline.testing import TestCode

HIV = TestCode.HIV_ANTIGEN_ANTIBODY
ON = TODAY


def seeded(store: Store, lot_id: str = "QC-1", **changes: object) -> LabQcStore:
    qc = LabQcStore(store)
    qc.add_lot(make_qc_lot(lot_id, **changes), actor=ACTOR, at=RUN_AT)  # type: ignore[arg-type]
    return qc


@pytest.fixture()
def seeded_qc(store: Store) -> LabQcStore:
    return seeded(store)


def status_of(qc: LabQcStore) -> QcTestStatus:
    return qc.status_for_test(HIV, on=ON)


def run_zs(qc: LabQcStore, lot_id: str, *zs: str, start: int = 0) -> QcVerdict:
    verdict = QcVerdict.ACCEPT
    for index, z in enumerate(zs):
        outcome = qc.record_run(lot_id, value_at_z(z), actor=ACTOR,
                                at=run_moment(start + index))
        verdict = outcome.evaluation.verdict
    return verdict


def test_lot_round_trips_exact_decimals(store: Store) -> None:
    qc = seeded(store, target_mean=Decimal("2.50"), target_sd=Decimal("0.30"))
    lot = qc.get_lot("QC-1")
    assert (lot.target_mean, lot.target_sd) == (Decimal("2.5"), Decimal("0.3"))
    assert qc.list_lots(test_code=HIV) == (lot,)
    assert qc.list_lots(level=QcLevel.HIGH) == ()
    refused("qc_lot_not_found", lambda: qc.get_lot("QC-X"))


def test_duplicate_and_expired_lots_are_refused(store: Store) -> None:
    qc = seeded(store)
    refused("duplicate_qc_lot",
            lambda: qc.add_lot(make_qc_lot(lot_number="OTHER"), actor=ACTOR, at=RUN_AT))
    refused("duplicate_qc_lot_number",
            lambda: qc.add_lot(make_qc_lot("QC-2"), actor=ACTOR, at=RUN_AT))
    # The same lot number at another level is different material.
    qc.add_lot(make_qc_lot("QC-3", level=QcLevel.HIGH), actor=ACTOR, at=RUN_AT)
    refused("qc_lot_expired_on_receipt",
            lambda: qc.add_lot(make_qc_lot("QC-4", lot_number="OLD",
                                           expiry_date=date(2026, 12, 1)),
                               actor=ACTOR, at=RUN_AT))
    refused("blank_actor", lambda: qc.add_lot(make_qc_lot("QC-5"), actor=" ", at=RUN_AT))


def test_runs_score_in_sequence_and_audit(store: Store, seeded_qc: LabQcStore) -> None:
    qc = seeded_qc
    first = qc.record_run("QC-1", value_at_z("2.5"), actor=ACTOR, at=run_moment(0))
    assert first.evaluation.verdict is QcVerdict.WARNING
    assert first.evaluation.rules == ("1-2s",)
    second = qc.record_run("QC-1", value_at_z("2.5"), actor=ACTOR, at=run_moment(1),
                           notes="repeat")
    assert second.evaluation.verdict is QcVerdict.REJECT
    assert second.evaluation.rules == ("1-2s", "2-2s")
    assert second.evaluation.z == Fraction(5, 2)
    assert [run.run_id for run in qc.runs_for("QC-1")] == ["QCR-QC-1-1", "QCR-QC-1-2"]
    assert qc.runs_for("QC-1", limit=1, offset=1)[0].notes == "repeat"
    actions = [str(row[0]) for row in store.query(
        "SELECT action FROM audit_log WHERE entity_id = 'QC-1' ORDER BY rowid")]
    assert actions == ["qc.lot_added", "qc.run_recorded", "qc.run_recorded"]


def test_expired_lot_cannot_run_and_order_is_kept(store: Store) -> None:
    qc = seeded(store, expiry_date=date(2026, 12, 31))
    qc.record_run("QC-1", value_at_z("0"), actor=ACTOR, at=run_moment(2))
    refused("qc_run_out_of_order",
            lambda: qc.record_run("QC-1", value_at_z("0"), actor=ACTOR, at=run_moment(1)))
    refused("qc_lot_expired",
            lambda: qc.record_run("QC-1", value_at_z("0"), actor=ACTOR,
                                  at=RUN_AT + timedelta(days=30)))
    # The expiry date itself is still runnable.
    qc.record_run("QC-1", value_at_z("0"), actor=ACTOR,
                  at=RUN_AT + timedelta(days=7))


def test_status_overall_and_blocking_levels(store: Store) -> None:
    qc = LabQcStore(store)
    assert qc.status_for_test(HIV, on=ON).overall == "no_qc"
    qc.add_lot(make_qc_lot(), actor=ACTOR, at=RUN_AT)
    assert qc.status_for_test(HIV, on=ON).overall == "no_runs"
    run_zs(qc, "QC-1", "2.5")
    status = status_of(qc)
    assert status.overall == "warning" and status.blocking == ()
    run_zs(qc, "QC-1", "2.5", start=1)
    status = status_of(qc)
    assert status.overall == "reject"
    assert [level.level for level in status.blocking] == [QcLevel.NORMAL]
    assert qc.blocking_levels([HIV, TestCode.SYPHILIS], on=ON) == status.blocking
    # A behaving run recovers the level: rejection is not sticky.
    run_zs(qc, "QC-1", "0", start=2)
    assert qc.status_for_test(HIV, on=ON).overall == "accept"


def test_replacement_lot_supersedes_rejected_history(seeded_qc: LabQcStore) -> None:
    qc = seeded_qc
    run_zs(qc, "QC-1", "3.5")
    assert qc.status_for_test(HIV, on=ON).overall == "reject"
    qc.add_lot(make_qc_lot("QC-2", lot_number="QC-2027-001"), actor=ACTOR, at=run_moment(1))
    status = status_of(qc)
    assert status.overall == "no_runs" and status.blocking == ()
    assert qc.verdict_for("QC-1") is QcVerdict.REJECT  # history still readable
    assert qc.verdict_for("QC-2") is None


def test_chart_windows_summary_but_not_rule_history(seeded_qc: LabQcStore) -> None:
    qc = seeded_qc
    run_zs(qc, "QC-1", *["0.5"] * 10)
    chart = qc.chart("QC-1", last=3)
    assert chart.summary.count == 3
    assert chart.summary.mean == Fraction(205, 2)
    assert [point.evaluation.rules for point in chart.points] == [(), (), ("10x",)]
    full = qc.chart("QC-1")
    assert full.summary.count == 10 and len(full.points) == 10
    refused("bad_last", lambda: qc.chart("QC-1", last=0))
    refused("qc_lot_not_found", lambda: qc.chart("QC-X"))


def test_expired_current_lot_is_flagged_not_hidden(store: Store) -> None:
    qc = seeded(store, expiry_date=date(2026, 12, 31))
    run_zs(qc, "QC-1", "3.5")
    status = qc.status_for_test(HIV, on=date(2027, 1, 15))
    normal = next(level for level in status.levels if level.level is QcLevel.NORMAL)
    assert normal.expired and normal.state == "reject"
    assert status.blocking == (normal,)


def test_rejected_qc_blocks_release_until_it_recovers(store: Store) -> None:
    seeded_store(store)
    complete_panel_negative(store, "DON-1")
    qc = seeded(store, test_code=TestCode.HIV_NAT)
    run_zs(qc, "QC-1", "2.5")  # warning only: release still allowed
    assert panel_of(store).evaluation.releasable is True
    run_zs(qc, "QC-1", "2.5", start=1)  # 2-2s rejection
    panel = panel_of(store)
    assert panel.evaluation.releasable is False
    assert panel.evaluation.blocking_codes == ("qc_rejected",)
    assert panel.evaluation.blocking[0].test_code is TestCode.HIV_NAT
    refused("release_blocked", lambda: release(store))
    run_zs(qc, "QC-1", "0", start=2)  # QC accepts again
    assert panel_of(store).evaluation.releasable is True
    assert release(store).donation_id == "DON-1"


def test_qc_for_tests_outside_the_panel_does_not_block(store: Store) -> None:
    seeded_store(store)
    complete_panel_negative(store, "DON-1")  # malaria not ordered
    qc = seeded(store, test_code=TestCode.MALARIA_ANTIBODY)
    run_zs(qc, "QC-1", "3.5")
    assert panel_of(store).evaluation.releasable is True
