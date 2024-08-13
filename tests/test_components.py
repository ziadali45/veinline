"""Domain tests: unit lifecycle, discard rules, processing expiry caps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from component_helpers import COLLECTED, DAY, HOUR, make_unit
from conftest import refused
from veinline.blood import ComponentType
from veinline.components import (
    ComponentStatus,
    DiscardReason,
    ProcessingAction,
    apply_processing,
    initial_expiry,
    validate_discard,
)
from veinline.donations import DonationStatus, DonationType

TERMINAL_FOR_TEST = frozenset(
    {
        ComponentStatus.DISCARDED,
        ComponentStatus.EXPIRED,
        ComponentStatus.POOLED,
        ComponentStatus.SPLIT,
    }
)
PLASMA = {"component_type": ComponentType.PLASMA, "volume_ml": 250}
FROZEN_PLASMA = {**PLASMA, "frozen_at": COLLECTED + 6 * HOUR}


@pytest.mark.parametrize(
    ("component_type", "days"),
    [
        (ComponentType.WHOLE_BLOOD, 35),
        (ComponentType.RED_CELLS, 42),
        (ComponentType.PLASMA, 365),
        (ComponentType.PLATELETS, 7),
        (ComponentType.CRYOPRECIPITATE, 365),
    ],
)
def test_initial_expiry(component_type: ComponentType, days: int) -> None:
    assert initial_expiry(component_type, COLLECTED) == COLLECTED + days * DAY


@pytest.mark.parametrize(
    ("start", "target", "allowed"),
    [
        (ComponentStatus.QUARANTINED, ComponentStatus.AVAILABLE, True),
        (ComponentStatus.QUARANTINED, ComponentStatus.POOLED, True),
        (ComponentStatus.QUARANTINED, ComponentStatus.SPLIT, True),
        (ComponentStatus.QUARANTINED, ComponentStatus.DISCARDED, True),
        (ComponentStatus.QUARANTINED, ComponentStatus.EXPIRED, True),
        (ComponentStatus.QUARANTINED, ComponentStatus.QUARANTINED, False),
        (ComponentStatus.AVAILABLE, ComponentStatus.DISCARDED, True),
        (ComponentStatus.AVAILABLE, ComponentStatus.EXPIRED, True),
        (ComponentStatus.AVAILABLE, ComponentStatus.SPLIT, True),
        (ComponentStatus.AVAILABLE, ComponentStatus.POOLED, False),
        (ComponentStatus.AVAILABLE, ComponentStatus.AVAILABLE, False),
        (ComponentStatus.AVAILABLE, ComponentStatus.QUARANTINED, False),
        (ComponentStatus.DISCARDED, ComponentStatus.AVAILABLE, False),
        (ComponentStatus.EXPIRED, ComponentStatus.DISCARDED, False),
        (ComponentStatus.POOLED, ComponentStatus.AVAILABLE, False),
        (ComponentStatus.SPLIT, ComponentStatus.DISCARDED, False),
        (ComponentStatus.AVAILABLE, ComponentStatus.RESERVED, True),
        (ComponentStatus.AVAILABLE, ComponentStatus.ISSUED, False),
        (ComponentStatus.RESERVED, ComponentStatus.ISSUED, True),
        (ComponentStatus.RESERVED, ComponentStatus.AVAILABLE, True),
        (ComponentStatus.RESERVED, ComponentStatus.SPLIT, False),
        (ComponentStatus.ISSUED, ComponentStatus.RETURN_QUARANTINE, True),
        (ComponentStatus.ISSUED, ComponentStatus.AVAILABLE, False),
        (ComponentStatus.RETURN_QUARANTINE, ComponentStatus.AVAILABLE, True),
        (ComponentStatus.RETURN_QUARANTINE, ComponentStatus.RESERVED, False),
    ],
)
def test_status_transitions(start: ComponentStatus, target: ComponentStatus, allowed: bool) -> None:
    extra = {"discard_reason": DiscardReason.CLOTTED} if start is ComponentStatus.DISCARDED else {}
    unit = make_unit(status=start, **extra)
    assert unit.can_transition_to(target) is allowed
    assert unit.is_terminal is (start in TERMINAL_FOR_TEST)
    if allowed:
        reason = DiscardReason.CLOTTED if target is ComponentStatus.DISCARDED else None
        moved = unit.transition_to(target, discard_reason=reason)
        assert (moved.status, moved.discard_reason) == (target, reason)
    else:
        refused("invalid_component_transition", lambda: unit.transition_to(target))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"volume_ml": 0}, "volume_ml_out_of_range"),
        ({"volume_ml": 2001}, "volume_ml_out_of_range"),
        ({"expires_at": COLLECTED}, "expiry_not_after_collection"),
        ({"created_at": COLLECTED - HOUR}, "created_before_collection"),
        ({"status": ComponentStatus.DISCARDED}, "discard_reason_required"),
        ({"discard_reason": DiscardReason.CLOTTED}, "discard_reason_on_live_unit"),
        ({"irradiated_at": COLLECTED - HOUR}, "processing_before_collection"),
        ({"thawed_at": COLLECTED + DAY}, "thawed_before_frozen"),
        ({"frozen_at": COLLECTED + 2 * DAY, "thawed_at": COLLECTED + DAY}, "thawed_before_frozen"),
        ({"collected_at": datetime(2026, 12, 24, 8, 0)}, "naive_datetime"),
    ],
)
def test_unit_invariants(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: make_unit(**overrides))


def test_unit_id_and_expiry_boundary() -> None:
    refused("invalid_unit_id", lambda: make_unit("bad id!"))
    unit = make_unit()
    unit.ensure_usable_at(unit.expires_at - timedelta(seconds=1))
    refused("component_expired", lambda: unit.ensure_usable_at(unit.expires_at))


def test_enum_parsing_and_discard_notes() -> None:
    assert ComponentStatus.parse("quarantined") is ComponentStatus.QUARANTINED
    assert DiscardReason.parse("bag-damage") is DiscardReason.BAG_DAMAGE
    assert DonationType.parse("double_red_cells") is DonationType.DOUBLE_RED_CELLS
    assert DonationStatus.parse("released") is DonationStatus.RELEASED
    assert ProcessingAction.parse("irradiate") is ProcessingAction.IRRADIATE
    refused("unknown_discard_reason", lambda: DiscardReason.parse("dropped_it"))
    assert ComponentStatus.parse("return_quarantine") is ComponentStatus.RETURN_QUARANTINE
    refused("unknown_component_status", lambda: ComponentStatus.parse("transfused"))
    assert validate_discard(DiscardReason.CLOTTED, "  ") == ""
    assert validate_discard(DiscardReason.OTHER, " label torn ") == "label torn"
    refused("discard_notes_required", lambda: validate_discard(DiscardReason.OTHER, "   "))


@pytest.mark.parametrize(
    ("overrides", "action", "at", "expires"),
    [
        ({}, ProcessingAction.IRRADIATE, 10 * DAY, 38 * DAY),
        ({}, ProcessingAction.IRRADIATE, 30 * DAY, 42 * DAY),  # cap never extends expiry
        ({"status": ComponentStatus.AVAILABLE}, ProcessingAction.IRRADIATE, 2 * DAY, 30 * DAY),
        ({}, ProcessingAction.WASH, 20 * DAY, 21 * DAY),
        (PLASMA, ProcessingAction.FREEZE, 24 * HOUR, 365 * DAY),  # freeze window boundary
        (FROZEN_PLASMA, ProcessingAction.THAW, 30 * DAY, 35 * DAY),
        (FROZEN_PLASMA, ProcessingAction.THAW, 363 * DAY, 365 * DAY),
        (
            {
                "component_type": ComponentType.CRYOPRECIPITATE,
                "volume_ml": 15,
                "frozen_at": COLLECTED + 6 * HOUR,
            },
            ProcessingAction.THAW,
            90 * DAY,
            90 * DAY + 6 * HOUR,
        ),
    ],
)
def test_processing_expiry_caps(
    overrides: dict[str, object], action: ProcessingAction, at: timedelta, expires: timedelta
) -> None:
    done = apply_processing(make_unit(**overrides), action, COLLECTED + at)
    assert done.expires_at == COLLECTED + expires


def test_processing_stamps_and_sequences() -> None:
    irradiated = apply_processing(make_unit(), ProcessingAction.IRRADIATE, COLLECTED + DAY)
    assert irradiated.irradiated_at == COLLECTED + DAY
    washed = apply_processing(irradiated, ProcessingAction.WASH, COLLECTED + 28 * DAY)
    assert (washed.washed_at, washed.expires_at) == (COLLECTED + 28 * DAY, COLLECTED + 29 * DAY)
    frozen = apply_processing(make_unit(**PLASMA), ProcessingAction.FREEZE, COLLECTED + 6 * HOUR)
    thawed = apply_processing(frozen, ProcessingAction.THAW, COLLECTED + 30 * DAY)
    assert (frozen.frozen_at, thawed.thawed_at) == (COLLECTED + 6 * HOUR, COLLECTED + 30 * DAY)
    plus_two = timezone(timedelta(hours=2))
    done = apply_processing(
        make_unit(), ProcessingAction.IRRADIATE, (COLLECTED + 10 * DAY).astimezone(plus_two)
    )
    assert done.expires_at == COLLECTED + 38 * DAY


@pytest.mark.parametrize(
    ("overrides", "action", "at", "code"),
    [
        (PLASMA, ProcessingAction.IRRADIATE, DAY, "irradiation_not_applicable"),
        (
            {"component_type": ComponentType.PLATELETS, "volume_ml": 60},
            ProcessingAction.IRRADIATE,
            DAY,
            "irradiation_not_applicable",
        ),
        (
            {"irradiated_at": COLLECTED + DAY},
            ProcessingAction.IRRADIATE,
            2 * DAY,
            "already_irradiated",
        ),
        (PLASMA, ProcessingAction.WASH, DAY, "washing_not_applicable"),
        ({"washed_at": COLLECTED + DAY}, ProcessingAction.WASH, DAY + HOUR, "already_washed"),
        ({}, ProcessingAction.FREEZE, DAY, "freezing_not_applicable"),
        ({}, ProcessingAction.THAW, DAY, "thawing_not_applicable"),
        (PLASMA, ProcessingAction.FREEZE, 24 * HOUR + timedelta(seconds=1), "freeze_window_missed"),
        (PLASMA, ProcessingAction.THAW, DAY, "not_frozen"),
        (FROZEN_PLASMA, ProcessingAction.FREEZE, 7 * HOUR, "already_frozen"),
        (FROZEN_PLASMA, ProcessingAction.THAW, 5 * HOUR, "thaw_before_freeze"),
        (
            {**FROZEN_PLASMA, "thawed_at": COLLECTED + DAY},
            ProcessingAction.THAW,
            2 * DAY,
            "already_thawed",
        ),
        (
            {**FROZEN_PLASMA, "thawed_at": COLLECTED + DAY},
            ProcessingAction.FREEZE,
            2 * DAY,
            "already_thawed",
        ),
        (
            {"status": ComponentStatus.DISCARDED, "discard_reason": DiscardReason.CLOTTED},
            ProcessingAction.IRRADIATE,
            DAY,
            "component_not_processable",
        ),
        (
            {"status": ComponentStatus.POOLED},
            ProcessingAction.IRRADIATE,
            DAY,
            "component_not_processable",
        ),
        (
            {"status": ComponentStatus.SPLIT},
            ProcessingAction.WASH,
            DAY,
            "component_not_processable",
        ),
        (
            {"status": ComponentStatus.EXPIRED},
            ProcessingAction.IRRADIATE,
            DAY,
            "component_not_processable",
        ),
        ({}, ProcessingAction.IRRADIATE, HOUR, "processing_before_creation"),
        ({}, ProcessingAction.IRRADIATE, 42 * DAY, "component_expired"),
    ],
)
def test_processing_refusals(
    overrides: dict[str, object], action: ProcessingAction, at: timedelta, code: str
) -> None:
    refused(code, lambda: apply_processing(make_unit(**overrides), action, COLLECTED + at))


def test_processing_naive_timestamp_refused() -> None:
    refused(
        "naive_datetime",
        lambda: apply_processing(make_unit(), ProcessingAction.IRRADIATE, datetime(2026, 12, 25)),
    )
