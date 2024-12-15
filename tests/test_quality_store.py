"""Store: nonconformance lifecycle, audit, and closure guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from conftest import ACTOR, NOW, refused
from veinline.quality import (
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
