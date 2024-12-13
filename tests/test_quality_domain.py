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
    Nonconformance,
    NonconformanceSeverity,
    NonconformanceStatus,
    QualityArea,
    validate_capa_action,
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
