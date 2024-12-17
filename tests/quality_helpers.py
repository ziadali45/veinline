"""Shared factories for quality domain, store, and CLI tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from conftest import NOW
from veinline.quality import (
    CapaAction,
    CapaKind,
    CapaStatus,
    DocumentRecord,
    Nonconformance,
    NonconformanceSeverity,
    QualityArea,
)


def make_nc(nc_id: str = "NC-1", **changes: object) -> Nonconformance:
    record = Nonconformance(nc_id, QualityArea.TESTING, NonconformanceSeverity.MAJOR,
                            "analyser QC skipped", NOW, "tech-1")
    return replace(record, **changes)  # type: ignore[arg-type]


def make_capa(capa_id: str = "CAPA-1", **changes: object) -> CapaAction:
    action = CapaAction(capa_id, "NC-1", CapaKind.CORRECTIVE, "retrain bench staff",
                        "quality-1", date(2027, 1, 15))
    return replace(action, **changes)  # type: ignore[arg-type]


def verified_capa(**changes: object) -> CapaAction:
    return make_capa("CAPA-1", status=CapaStatus.VERIFIED, completed_at=NOW,
                     effectiveness_check="audited", verified_at=NOW,
                     verified_by="quality-2", **changes)


def make_document(document_id: str = "SOP-QC-01", **changes: object) -> DocumentRecord:
    document = DocumentRecord(document_id, "Analyser QC", "2.1", date(2027, 6, 1),
                              effective_date=date(2026, 12, 1))
    return replace(document, **changes)  # type: ignore[arg-type]
