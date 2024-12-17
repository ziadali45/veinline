"""Store: nonconformance lifecycle, audit, and closure guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from conftest import ACTOR, NOW, refused
from veinline.quality import (
    CapaAction,
    CapaKind,
    CapaStatus,
    DocumentRecord,
    DocumentStatus,
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
)
from veinline.quality_store import QualityStore
from veinline.store import Store


def make_nc(nc_id: str = "NC-1", **changes: object) -> Nonconformance:
    record = Nonconformance(nc_id, QualityArea.TESTING, NonconformanceSeverity.MAJOR,
                            "analyser QC skipped", NOW, "tech-1")
    return replace(record, **changes)  # type: ignore[arg-type]


@pytest.fixture()
def quality(store: Store) -> QualityStore:
    return QualityStore(store)


def test_raise_and_read_back_with_audit(quality: QualityStore, store: Store) -> None:
    raised = quality.raise_nonconformance(make_nc(linked_entity_type="donation",
                                                  linked_entity_id="DON-1"), actor=ACTOR)
    assert raised.status is NonconformanceStatus.OPEN
    assert quality.get_nonconformance("NC-1").linked_entity_id == "DON-1"
    trail = store.audit_trail("nonconformance", "NC-1")
    assert [row["action"] for row in trail] == ["nonconformance.raise"]
    assert trail[0]["actor"] == ACTOR


def test_raise_refuses_duplicates_and_non_open_start(quality: QualityStore) -> None:
    quality.raise_nonconformance(make_nc(), actor=ACTOR)
    refused("duplicate_nonconformance",
            lambda: quality.raise_nonconformance(make_nc(), actor=ACTOR))
    refused("nonconformance_must_start_open", lambda: quality.raise_nonconformance(
        make_nc("NC-2", status=NonconformanceStatus.UNDER_INVESTIGATION), actor=ACTOR))
    refused("nonconformance_not_found", lambda: quality.get_nonconformance("NC-404"))


def test_raise_requires_an_actor(quality: QualityStore) -> None:
    refused("blank_actor", lambda: quality.raise_nonconformance(make_nc(), actor="  "))


def test_list_filters_by_area_severity_and_status(quality: QualityStore) -> None:
    quality.raise_nonconformance(make_nc(), actor=ACTOR)
    quality.raise_nonconformance(make_nc(
        "NC-2", area=QualityArea.DISPATCH, severity=NonconformanceSeverity.CRITICAL),
        actor=ACTOR)
    assert [r.nonconformance_id for r in quality.list_nonconformances()] == ["NC-1", "NC-2"]
    by_area = quality.list_nonconformances(area=QualityArea.DISPATCH)
    assert [r.nonconformance_id for r in by_area] == ["NC-2"]
    critical = quality.list_nonconformances(severity=NonconformanceSeverity.CRITICAL,
                                            status=NonconformanceStatus.OPEN)
    assert [r.nonconformance_id for r in critical] == ["NC-2"]
    assert quality.list_nonconformances(status=NonconformanceStatus.CLOSED) == ()


def test_investigate_then_close_minor_without_capa(
        quality: QualityStore, store: Store) -> None:
    quality.raise_nonconformance(
        make_nc(severity=NonconformanceSeverity.MINOR), actor=ACTOR)
    refused("invalid_nonconformance_transition", lambda: quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=1), root_cause="rota gap"))
    investigating = quality.investigate_nonconformance("NC-1", actor=ACTOR)
    assert investigating.status is NonconformanceStatus.UNDER_INVESTIGATION
    refused("invalid_nonconformance_transition",
            lambda: quality.investigate_nonconformance("NC-1", actor=ACTOR))
    # No root cause recorded yet: closure validation refuses.
    refused("root_cause_required", lambda: quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=2)))
    closed = quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=2), root_cause="rota gap")
    assert closed.is_closed and closed.closed_at == NOW + timedelta(days=2)
    refused("nonconformance_already_closed", lambda: quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=3)))
    actions = [row["action"] for row in store.audit_trail("nonconformance", "NC-1")]
    assert actions == ["nonconformance.raise", "nonconformance.investigate",
                       "nonconformance.close"]


def make_capa(capa_id: str = "CAPA-1", **changes: object) -> CapaAction:
    action = CapaAction(capa_id, "NC-1", CapaKind.CORRECTIVE, "retrain bench staff",
                        "quality-1", date(2027, 1, 15))
    return replace(action, **changes)  # type: ignore[arg-type]


def investigated(
        quality: QualityStore,
        severity: NonconformanceSeverity = NonconformanceSeverity.MAJOR) -> None:
    quality.raise_nonconformance(make_nc(severity=severity), actor=ACTOR)
    quality.investigate_nonconformance("NC-1", actor=ACTOR, root_cause="rota gap")


def test_capa_needs_root_cause_and_plans_the_record(
        quality: QualityStore, store: Store) -> None:
    quality.raise_nonconformance(make_nc(), actor=ACTOR)
    refused("root_cause_required", lambda: quality.add_capa_action(make_capa(), actor=ACTOR))
    quality.investigate_nonconformance("NC-1", actor=ACTOR, root_cause="rota gap")
    added = quality.add_capa_action(make_capa(), actor=ACTOR)
    assert added.status is CapaStatus.PLANNED
    assert quality.get_nonconformance("NC-1").status is NonconformanceStatus.CAPA_PLANNED
    refused("duplicate_capa_action",
            lambda: quality.add_capa_action(make_capa(), actor=ACTOR))
    refused("capa_due_before_reported", lambda: quality.add_capa_action(
        make_capa("CAPA-2", due_date=date(2026, 12, 1)), actor=ACTOR))
    actions = [row["action"] for row in store.audit_trail("nonconformance", "NC-1")]
    assert actions[-1] == "nonconformance.plan"
    assert [row["action"] for row in store.audit_trail("capa", "CAPA-1")] == ["capa.add"]


def test_capa_progress_verify_then_critical_close(
        quality: QualityStore, store: Store) -> None:
    investigated(quality, severity=NonconformanceSeverity.CRITICAL)
    quality.add_capa_action(make_capa(), actor=ACTOR)
    refused("capa_actions_unverified", lambda: quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=3)))
    refused("capa_verify_required", lambda: quality.progress_capa_action(
        "CAPA-1", CapaStatus.VERIFIED, actor=ACTOR, at=NOW + timedelta(days=3)))
    refused("invalid_capa_transition", lambda: quality.verify_capa_action(
        "CAPA-1", actor=ACTOR, at=NOW + timedelta(days=3), effectiveness_check="audited"))
    working = quality.progress_capa_action(
        "CAPA-1", CapaStatus.IN_PROGRESS, actor=ACTOR, at=NOW + timedelta(days=3))
    assert working.completed_at is None
    done = quality.progress_capa_action(
        "CAPA-1", CapaStatus.DONE, actor=ACTOR, at=NOW + timedelta(days=10))
    assert done.completed_at == NOW + timedelta(days=10)
    refused("effectiveness_check_required", lambda: quality.verify_capa_action(
        "CAPA-1", actor=ACTOR, at=NOW + timedelta(days=20), effectiveness_check=" "))
    verified = quality.verify_capa_action(
        "CAPA-1", actor=ACTOR, at=NOW + timedelta(days=20),
        effectiveness_check="QC log complete for 30 days")
    assert verified.verified_by == ACTOR
    assert quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=21)).is_closed
    refused("capa_on_closed_nonconformance",
            lambda: quality.add_capa_action(make_capa("CAPA-9"), actor=ACTOR))
    capa_actions = [row["action"] for row in store.audit_trail("capa", "CAPA-1")]
    assert capa_actions == ["capa.add", "capa.progress", "capa.progress", "capa.verify"]


def test_critical_with_only_preventive_action_cannot_close(quality: QualityStore) -> None:
    investigated(quality, severity=NonconformanceSeverity.CRITICAL)
    quality.add_capa_action(make_capa(kind=CapaKind.PREVENTIVE), actor=ACTOR)
    quality.progress_capa_action("CAPA-1", CapaStatus.DONE, actor=ACTOR,
                                 at=NOW + timedelta(days=5))
    quality.verify_capa_action("CAPA-1", actor=ACTOR, at=NOW + timedelta(days=6),
                               effectiveness_check="rota audited")
    refused("critical_requires_corrective_action", lambda: quality.close_nonconformance(
        "NC-1", actor=ACTOR, at=NOW + timedelta(days=7)))
    refused("capa_action_not_found", lambda: quality.get_capa_action("CAPA-404"))


def make_document(document_id: str = "SOP-QC-01", **changes: object) -> DocumentRecord:
    document = DocumentRecord(document_id, "Analyser QC", "2.1", date(2027, 6, 1),
                              effective_date=date(2026, 12, 1))
    return replace(document, **changes)  # type: ignore[arg-type]


def test_register_and_supersede_document_chain(
        quality: QualityStore, store: Store) -> None:
    quality.register_document(make_document(), actor=ACTOR)
    refused("duplicate_document",
            lambda: quality.register_document(make_document(), actor=ACTOR))
    refused("document_must_not_start_superseded", lambda: quality.register_document(
        make_document("SOP-OLD", status=DocumentStatus.SUPERSEDED), actor=ACTOR))
    refused("document_supersedes_via_supersede", lambda: quality.register_document(
        make_document("SOP-QC-02", supersedes_id="SOP-QC-01"), actor=ACTOR))
    replacement = make_document("SOP-QC-02", version="3.0", review_due_date=date(2028, 1, 1),
                                effective_date=date(2027, 1, 1))
    superseding = quality.supersede_document("SOP-QC-01", replacement, actor=ACTOR)
    assert superseding.supersedes_id == "SOP-QC-01"
    assert quality.get_document("SOP-QC-01").status is DocumentStatus.SUPERSEDED
    effective = quality.list_documents(status=DocumentStatus.EFFECTIVE)
    assert [doc.document_id for doc in effective] == ["SOP-QC-02"]
    refused("invalid_document_transition",
            lambda: quality.supersede_document("SOP-QC-01", make_document("SOP-QC-03"),
                                               actor=ACTOR))
    refused("document_not_found", lambda: quality.get_document("SOP-404"))
    old_actions = [row["action"] for row in store.audit_trail("document", "SOP-QC-01")]
    assert old_actions == ["document.add", "document.supersede"]


def test_superseding_version_must_be_effective_and_not_backdated(
        quality: QualityStore) -> None:
    quality.register_document(make_document(), actor=ACTOR)
    draft = make_document("SOP-QC-02", status=DocumentStatus.DRAFT, effective_date=None)
    refused("superseding_document_must_be_effective",
            lambda: quality.supersede_document("SOP-QC-01", draft, actor=ACTOR))
    backdated = make_document("SOP-QC-02", effective_date=date(2026, 11, 1))
    refused("superseding_effective_before_current",
            lambda: quality.supersede_document("SOP-QC-01", backdated, actor=ACTOR))
    assert quality.get_document("SOP-QC-01").status is DocumentStatus.EFFECTIVE


def test_overdue_report_and_summary_counts(quality: QualityStore) -> None:
    investigated(quality, severity=NonconformanceSeverity.CRITICAL)
    quality.add_capa_action(make_capa(due_date=date(2027, 1, 10)), actor=ACTOR)
    quality.add_capa_action(make_capa("CAPA-2", kind=CapaKind.PREVENTIVE,
                                      due_date=date(2027, 3, 1)), actor=ACTOR)
    quality.register_document(make_document(review_due_date=date(2027, 1, 5)), actor=ACTOR)
    quality.register_document(make_document(
        "SOP-DRAFT", status=DocumentStatus.DRAFT, effective_date=None,
        review_due_date=date(2027, 1, 5)), actor=ACTOR)
    assert quality.overdue_report(date(2027, 1, 10)).total == 1  # document only; CAPA due today
    report = quality.overdue_report(date(2027, 1, 20))
    assert [action.capa_id for action in report.capa_actions] == ["CAPA-1"]
    assert [doc.document_id for doc in report.documents] == ["SOP-QC-01"]
    summary = quality.quality_summary(date(2027, 1, 20))
    assert summary.by_area["testing"] == 1 and summary.by_area["dispatch"] == 0
    assert summary.by_severity["critical"] == 1
    assert summary.by_status["capa_planned"] == 1
    assert summary.unverified_capa == 2 and summary.overdue_capa == 1
    assert summary.effective_documents == 1 and summary.overdue_document_reviews == 1
