"""Haemovigilance domain: event validation and investigation states."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import NOW, refused
from veinline.haemovigilance import (
    AdverseEvent,
    AdverseReactionType,
    EventOutcome,
    Imputability,
    InvestigationStatus,
    OnsetTiming,
    recall_decision,
    validate_adverse_event,
)
from veinline.reactions import ReactionSeverity


def make_event(**overrides: object) -> AdverseEvent:
    fields: dict[str, object] = {
        "event_id": "AE-1", "unit_id": "DON-1-RC1", "hospital_id": "H-1",
        "reported_at": NOW, "onset_timing": OnsetTiming.IMMEDIATE,
        "reaction_type": AdverseReactionType.HAEMOLYTIC,
        "severity": ReactionSeverity.SEVERE, "imputability": Imputability.PROBABLE,
        "outcome": EventOutcome.RECOVERING, "description": "rigors and dark urine",
    }
    fields.update(overrides)
    return AdverseEvent(**fields)  # type: ignore[arg-type]


def test_validate_normalises_text_fields() -> None:
    cleaned = validate_adverse_event(
        make_event(event_id=" AE-1 ", description="  rigors  "), now=NOW)
    assert (cleaned.event_id, cleaned.description) == ("AE-1", "rigors")
    assert cleaned.status is InvestigationStatus.REPORTED and not cleaned.is_concluded


@pytest.mark.parametrize(("overrides", "code"), [
    ({"event_id": "AE 1"}, "invalid_event_id"),
    ({"unit_id": ""}, "invalid_unit_id"),
    ({"hospital_id": "H/1"}, "invalid_hospital_id"),
    ({"description": "   "}, "blank_description"),
    ({"reported_at": NOW + timedelta(hours=1)}, "future_reported_at"),
    ({"outcome": EventOutcome.FATAL, "severity": ReactionSeverity.MODERATE},
     "fatal_outcome_not_severe"),
    ({"status": InvestigationStatus.CONCLUDED, "concluded_at": NOW}, "findings_required"),
    ({"status": InvestigationStatus.CONCLUDED, "findings": "clerical error"},
     "concluded_at_required"),
    ({"status": InvestigationStatus.CONCLUDED, "findings": "clerical error",
      "concluded_at": NOW - timedelta(hours=1)}, "concluded_before_reported"),
    ({"concluded_at": NOW}, "concluded_at_on_open_event"),
])
def test_validate_refuses_inconsistent_events(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_adverse_event(make_event(**overrides), now=NOW))


def test_validate_refuses_naive_reported_at() -> None:
    naive = make_event(reported_at=NOW.replace(tzinfo=None))
    refused("naive_datetime", lambda: validate_adverse_event(naive, now=NOW))


def test_investigation_moves_reported_to_concluded_in_order() -> None:
    investigating = make_event().transition_to(InvestigationStatus.UNDER_INVESTIGATION)
    concluded = investigating.transition_to(InvestigationStatus.CONCLUDED)
    assert concluded.is_concluded
    refused("invalid_adverse_event_transition",
            lambda: make_event().transition_to(InvestigationStatus.CONCLUDED))
    refused("invalid_adverse_event_transition",
            lambda: concluded.transition_to(InvestigationStatus.UNDER_INVESTIGATION))
    refused("invalid_adverse_event_transition",
            lambda: investigating.transition_to(InvestigationStatus.REPORTED))


@pytest.mark.parametrize(("parse", "text", "code"), [
    (OnsetTiming.parse, "sudden", "unknown_onset_timing"),
    (AdverseReactionType.parse, "anaphylactic", "unknown_reaction_type"),
    (Imputability.parse, "certain", "unknown_imputability"),
    (EventOutcome.parse, "died", "unknown_event_outcome"),
    (InvestigationStatus.parse, "open", "unknown_investigation_status"),
])
def test_enum_parsers_refuse_unknown_values(parse: object, text: str, code: str) -> None:
    refused(code, lambda: parse(text))  # type: ignore[operator]


def test_enum_parsers_accept_stored_values() -> None:
    assert AdverseReactionType.parse("TRALI") is AdverseReactionType.TRALI
    assert Imputability.parse("probable") is Imputability.PROBABLE
    assert InvestigationStatus.parse("under-investigation") is (
        InvestigationStatus.UNDER_INVESTIGATION)


@pytest.mark.parametrize(("kind", "blame", "severity", "required", "reason"), [
    (AdverseReactionType.HAEMOLYTIC, Imputability.DEFINITE, ReactionSeverity.MILD,
     True, "definite_haemolytic"),
    (AdverseReactionType.BACTERIAL, Imputability.PROBABLE, ReactionSeverity.MODERATE,
     True, "probable_bacterial"),
    (AdverseReactionType.TRALI, Imputability.POSSIBLE, ReactionSeverity.SEVERE,
     True, "possible_severe_trali"),
    (AdverseReactionType.TRALI, Imputability.POSSIBLE, ReactionSeverity.MODERATE,
     False, "possible_non_severe_trali"),
    (AdverseReactionType.HAEMOLYTIC, Imputability.EXCLUDED, ReactionSeverity.SEVERE,
     False, "imputability_excluded"),
    (AdverseReactionType.BACTERIAL, Imputability.UNLIKELY, ReactionSeverity.SEVERE,
     False, "imputability_unlikely"),
    (AdverseReactionType.OTHER, Imputability.POSSIBLE, ReactionSeverity.SEVERE,
     True, "possible_severe_other"),
    (AdverseReactionType.OTHER, Imputability.DEFINITE, ReactionSeverity.MODERATE,
     False, "other_not_severe"),
    (AdverseReactionType.FEBRILE, Imputability.DEFINITE, ReactionSeverity.SEVERE,
     False, "recipient_side_febrile"),
    (AdverseReactionType.ALLERGIC, Imputability.PROBABLE, ReactionSeverity.SEVERE,
     False, "recipient_side_allergic"),
    (AdverseReactionType.TACO, Imputability.DEFINITE, ReactionSeverity.SEVERE,
     False, "recipient_side_taco"),
])
def test_recall_decision_matrix(kind: AdverseReactionType, blame: Imputability,
                                severity: ReactionSeverity, required: bool,
                                reason: str) -> None:
    event = make_event(reaction_type=kind, imputability=blame, severity=severity)
    decision = recall_decision(event)
    assert (decision.required, decision.reason) == (required, reason)
