"""Domain: nonconformance and CAPA rules, before any storage."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from conftest import NOW, refused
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
    closure_refusal,
    validate_capa_action,
    validate_document,
    validate_nonconformance,
)


def make_nc(**changes: object) -> Nonconformance:
    record = Nonconformance("NC-1", QualityArea.TESTING, NonconformanceSeverity.MAJOR,
                            "analyser QC skipped", NOW, "tech-1")
    return replace(record, **changes)  # type: ignore[arg-type]


def make_capa(**changes: object) -> CapaAction:
    action = CapaAction("CAPA-1", "NC-1", CapaKind.CORRECTIVE, "retrain bench staff",
                        "quality-1", date(2027, 1, 15))
    return replace(action, **changes)  # type: ignore[arg-type]


def test_area_and_severity_parse_with_short_field_codes() -> None:
    assert QualityArea.parse("dispatch") is QualityArea.DISPATCH
    assert NonconformanceSeverity.parse("critical") is NonconformanceSeverity.CRITICAL
    refused("unknown_area", lambda: QualityArea.parse("warehouse"))
    refused("unknown_severity", lambda: NonconformanceSeverity.parse("severe"))


def test_nonconformance_normalises_text_and_link() -> None:
    checked = validate_nonconformance(make_nc(
        description="  QC skipped  ", linked_entity_type="component_unit",
        linked_entity_id="U-9"))
    assert checked.description == "QC skipped"
    assert checked.linked_entity_id == "U-9"
    assert checked.status is NonconformanceStatus.OPEN


@pytest.mark.parametrize("changes", [
    {"linked_entity_type": "component_unit"}, {"linked_entity_id": "U-9"}])
def test_linked_entity_needs_both_halves(changes: dict[str, object]) -> None:
    refused("linked_entity_incomplete", lambda: validate_nonconformance(make_nc(**changes)))


def test_blank_description_and_bad_id_are_refused() -> None:
    refused("blank_description", lambda: validate_nonconformance(make_nc(description=" ")))
    refused("invalid_nonconformance_id",
            lambda: validate_nonconformance(make_nc(nonconformance_id="NC 1")))


def test_naive_reported_at_is_refused() -> None:
    naive = datetime(2026, 12, 24, 9, 30)
    refused("naive_datetime", lambda: validate_nonconformance(make_nc(reported_at=naive)))


def test_investigation_must_precede_closure() -> None:
    refused("invalid_nonconformance_transition",
            lambda: make_nc().transition_to(NonconformanceStatus.CLOSED))
    investigating = make_nc().transition_to(NonconformanceStatus.UNDER_INVESTIGATION)
    assert investigating.transition_to(NonconformanceStatus.CLOSED).is_closed
    closed = replace(investigating, status=NonconformanceStatus.CLOSED, closed_at=NOW)
    refused("invalid_nonconformance_transition",
            lambda: closed.transition_to(NonconformanceStatus.OPEN))


def test_root_cause_required_once_capa_is_planned() -> None:
    planned = make_nc(status=NonconformanceStatus.CAPA_PLANNED)
    refused("root_cause_required", lambda: validate_nonconformance(planned))
    assert validate_nonconformance(replace(planned, root_cause="rota gap")).root_cause


def test_closed_record_carries_a_sane_closed_at() -> None:
    base = make_nc(status=NonconformanceStatus.CLOSED, root_cause="rota gap")
    refused("closed_at_required", lambda: validate_nonconformance(base))
    early = replace(base, closed_at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    refused("closed_before_reported", lambda: validate_nonconformance(early))
    refused("closed_at_on_open_record",
            lambda: validate_nonconformance(make_nc(closed_at=NOW)))


def test_capa_lifecycle_and_overdue_rule() -> None:
    action = make_capa()
    assert not action.is_overdue(date(2027, 1, 15))  # due that day is not overdue
    assert action.is_overdue(date(2027, 1, 20))
    assert action.days_overdue(date(2027, 1, 20)) == 5
    done = replace(action.transition_to(CapaStatus.DONE), completed_at=NOW)
    assert done.is_overdue(date(2027, 1, 20))  # done but unverified still chases
    verified = replace(done.transition_to(CapaStatus.VERIFIED),
                       effectiveness_check="QC log complete for 30 days",
                       verified_at=NOW, verified_by="quality-2")
    assert not verified.is_overdue(date(2027, 2, 1))
    refused("invalid_capa_transition", lambda: action.transition_to(CapaStatus.VERIFIED))


def test_capa_state_details_must_match_status() -> None:
    refused("completed_at_required",
            lambda: validate_capa_action(make_capa(status=CapaStatus.DONE)))
    refused("completed_at_on_open_action",
            lambda: validate_capa_action(make_capa(completed_at=NOW)))
    unverified = make_capa(status=CapaStatus.VERIFIED, completed_at=NOW)
    refused("effectiveness_check_required", lambda: validate_capa_action(unverified))
    checked = replace(unverified, effectiveness_check="audited")
    refused("verified_by_required", lambda: validate_capa_action(checked))
    refused("verification_on_unverified_action",
            lambda: validate_capa_action(make_capa(verified_by="quality-2")))


def verified_capa(**changes: object) -> CapaAction:
    return make_capa(status=CapaStatus.VERIFIED, completed_at=NOW,
                     effectiveness_check="audited", verified_at=NOW,
                     verified_by="quality-2", **changes)


def test_closure_refused_until_every_action_is_verified() -> None:
    record = make_nc(status=NonconformanceStatus.CAPA_PLANNED, root_cause="rota gap")
    assert closure_refusal(record, (make_capa(),)) == "capa_actions_unverified"
    done = make_capa(status=CapaStatus.DONE, completed_at=NOW)
    assert closure_refusal(record, (done,)) == "capa_actions_unverified"
    assert closure_refusal(record, (verified_capa(),)) is None
    assert closure_refusal(record, ()) is None  # major may close on investigation alone


def test_critical_closure_needs_a_corrective_action() -> None:
    critical = make_nc(severity=NonconformanceSeverity.CRITICAL,
                       status=NonconformanceStatus.CAPA_PLANNED, root_cause="rota gap")
    preventive = verified_capa(kind=CapaKind.PREVENTIVE)
    assert closure_refusal(critical, (preventive,)) == "critical_requires_corrective_action"
    assert closure_refusal(critical, ()) == "critical_requires_corrective_action"
    assert closure_refusal(critical, (preventive, verified_capa())) is None
    closed = replace(critical, status=NonconformanceStatus.CLOSED, closed_at=NOW)
    assert closure_refusal(closed, ()) == "nonconformance_already_closed"


def make_document(**changes: object) -> DocumentRecord:
    document = DocumentRecord("SOP-QC-01", "Analyser QC", "2.1", date(2027, 6, 1),
                              effective_date=date(2026, 12, 1))
    return replace(document, **changes)  # type: ignore[arg-type]


def test_document_review_overdue_only_while_effective() -> None:
    document = make_document()
    assert not document.review_overdue(date(2027, 6, 1))
    assert document.review_overdue(date(2027, 6, 11))
    assert document.days_review_overdue(date(2027, 6, 11)) == 10
    superseded = document.transition_to(DocumentStatus.SUPERSEDED)
    assert not superseded.review_overdue(date(2027, 6, 11))
    refused("invalid_document_transition",
            lambda: superseded.transition_to(DocumentStatus.EFFECTIVE))


def test_document_validation_rules() -> None:
    assert validate_document(make_document(title="  Analyser QC ")).title == "Analyser QC"
    refused("invalid_document_version",
            lambda: validate_document(make_document(version="v2")))
    refused("document_supersedes_itself",
            lambda: validate_document(make_document(supersedes_id="SOP-QC-01")))
    refused("effective_date_required",
            lambda: validate_document(make_document(effective_date=None)))
    draft = make_document(status=DocumentStatus.DRAFT)
    refused("effective_date_on_draft", lambda: validate_document(draft))
    assert validate_document(replace(draft, effective_date=None)).status is DocumentStatus.DRAFT
    refused("review_due_not_after_effective",
            lambda: validate_document(make_document(review_due_date=date(2026, 12, 1))))
