"""Donation domain rules: type policy, volumes, lifecycle, labels."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import NOW, raises_code
from veinline.blood import BloodGroup
from veinline.donations import (
    Donation,
    DonationKind,
    DonationStatus,
    DonationType,
    IntervalKind,
    VolumeClass,
    classify_volume,
    ensure_donation_transition,
    require_plausible_haemoglobin,
    require_recordable_volume,
    suitable_for_component_preparation,
    validate_donation,
)
from veinline.labels import (
    format_label,
    label_check,
    parse_label,
    require_valid_label,
    verify_label,
)

WHOLE = DonationType.WHOLE_BLOOD
PLATELET = DonationType.PLATELET_APHERESIS
PLASMA = DonationType.PLASMA_APHERESIS
DOUBLE = DonationType.DOUBLE_RED_CELLS


@pytest.mark.parametrize(
    ("donation_type", "target", "kind", "interval"),
    [
        (WHOLE, 450, DonationKind.WHOLE_BLOOD, IntervalKind.WHOLE_BLOOD),
        (PLATELET, 300, DonationKind.PLATELETS, IntervalKind.PLATELET),
        (PLASMA, 650, DonationKind.WHOLE_BLOOD, IntervalKind.NONE),
        (DOUBLE, 400, DonationKind.WHOLE_BLOOD, IntervalKind.WHOLE_BLOOD),
    ],
)
def test_donation_type_policies(
    donation_type: DonationType, target: int, kind: DonationKind, interval: IntervalKind
) -> None:
    policy = donation_type.policy
    assert policy.target_volume_ml == target
    assert policy.eligibility_kind is kind
    assert policy.interval_kind is interval
    assert policy.min_recordable_ml < policy.min_acceptable_ml <= target
    assert target <= policy.max_acceptable_ml < policy.max_recordable_ml


@pytest.mark.parametrize(
    ("donation_type", "volume", "expected"),
    [
        (WHOLE, 404, VolumeClass.UNDER_VOLUME),
        (WHOLE, 405, VolumeClass.ACCEPTABLE),
        (WHOLE, 450, VolumeClass.ACCEPTABLE),
        (WHOLE, 495, VolumeClass.ACCEPTABLE),
        (WHOLE, 496, VolumeClass.OVER_VOLUME),
        (PLATELET, 199, VolumeClass.UNDER_VOLUME),
        (PLATELET, 200, VolumeClass.ACCEPTABLE),
        (PLATELET, 400, VolumeClass.ACCEPTABLE),
        (PLATELET, 401, VolumeClass.OVER_VOLUME),
        (PLASMA, 499, VolumeClass.UNDER_VOLUME),
        (PLASMA, 500, VolumeClass.ACCEPTABLE),
        (PLASMA, 800, VolumeClass.ACCEPTABLE),
        (PLASMA, 801, VolumeClass.OVER_VOLUME),
        (DOUBLE, 359, VolumeClass.UNDER_VOLUME),
        (DOUBLE, 360, VolumeClass.ACCEPTABLE),
        (DOUBLE, 440, VolumeClass.ACCEPTABLE),
        (DOUBLE, 441, VolumeClass.OVER_VOLUME),
    ],
)
def test_volume_classification_boundaries(
    donation_type: DonationType, volume: int, expected: VolumeClass
) -> None:
    assert classify_volume(donation_type, volume) is expected


@pytest.mark.parametrize(
    ("donation_type", "volume", "suitable"),
    [
        (WHOLE, 300, False),
        (WHOLE, 404, False),
        (WHOLE, 405, True),
        (WHOLE, 520, True),
        (PLATELET, 150, False),
        (PLASMA, 650, True),
        (DOUBLE, 300, False),
    ],
)
def test_under_volume_not_suitable_for_components(
    donation_type: DonationType, volume: int, suitable: bool
) -> None:
    assert suitable_for_component_preparation(donation_type, volume) is suitable


@pytest.mark.parametrize(
    ("donation_type", "volume", "ok"),
    [
        (WHOLE, 99, False),
        (WHOLE, 100, True),
        (WHOLE, 650, True),
        (WHOLE, 651, False),
        (PLATELET, 49, False),
        (PLATELET, 500, True),
        (PLATELET, 501, False),
        (PLASMA, 1000, True),
        (PLASMA, 1001, False),
        (DOUBLE, 550, True),
        (DOUBLE, 551, False),
    ],
)
def test_recordable_volume_band(donation_type: DonationType, volume: int, ok: bool) -> None:
    if ok:
        assert require_recordable_volume(donation_type, volume) == volume
    else:
        with raises_code("volume_ml_out_of_range"):
            require_recordable_volume(donation_type, volume)


@pytest.mark.parametrize(
    ("value", "ok"), [(49, False), (50, True), (140, True), (220, True), (221, False)]
)
def test_plausible_haemoglobin_band(value: int, ok: bool) -> None:
    if ok:
        assert require_plausible_haemoglobin(value) == value
    else:
        with raises_code("haemoglobin_g_l_out_of_range"):
            require_plausible_haemoglobin(value)


@pytest.mark.parametrize(
    ("current", "target", "allowed"),
    [
        (DonationStatus.COLLECTED, DonationStatus.QUARANTINED, True),
        (DonationStatus.COLLECTED, DonationStatus.DISCARDED, True),
        (DonationStatus.COLLECTED, DonationStatus.RELEASED, False),
        (DonationStatus.QUARANTINED, DonationStatus.RELEASED, True),
        (DonationStatus.QUARANTINED, DonationStatus.DISCARDED, True),
        (DonationStatus.QUARANTINED, DonationStatus.COLLECTED, False),
        (DonationStatus.RELEASED, DonationStatus.DISCARDED, False),
        (DonationStatus.RELEASED, DonationStatus.QUARANTINED, False),
        (DonationStatus.DISCARDED, DonationStatus.QUARANTINED, False),
        (DonationStatus.DISCARDED, DonationStatus.RELEASED, False),
    ],
)
def test_donation_transition_table(
    current: DonationStatus, target: DonationStatus, allowed: bool
) -> None:
    if allowed:
        ensure_donation_transition(current, target, reason="documented")
    else:
        with raises_code("invalid_donation_transition"):
            ensure_donation_transition(current, target, reason="documented")


def test_discard_requires_reason_and_trims_it() -> None:
    with raises_code("blank_discard_reason"):
        ensure_donation_transition(DonationStatus.COLLECTED, DonationStatus.DISCARDED)
    cleaned = ensure_donation_transition(
        DonationStatus.QUARANTINED, DonationStatus.DISCARDED, reason="  leaking bag  "
    )
    assert cleaned == "leaking bag"
    assert DonationStatus.RELEASED.is_terminal
    assert DonationStatus.DISCARDED.is_terminal
    assert not DonationStatus.COLLECTED.is_terminal


def _donation(**overrides: object) -> Donation:
    fields: dict[str, object] = {
        "donation_id": "DON-1",
        "donor_id": "D-1",
        "donation_type": WHOLE,
        "blood_group": BloodGroup.O_NEG,
        "collected_at": NOW - timedelta(days=1),
        "volume_ml": 450,
        "haemoglobin_g_l": 140,
    }
    fields.update(overrides)
    return Donation(**fields)  # type: ignore[arg-type]


def test_validate_donation_accepts_plausible_capture() -> None:
    donation = _donation()
    assert validate_donation(donation, now=NOW) is donation
    assert donation.volume_class is VolumeClass.ACCEPTABLE
    assert donation.suitable_for_components
    assert donation.label == format_label("DON-1")


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"donation_id": "bad id"}, "invalid_donation_id"),
        ({"volume_ml": 40}, "volume_ml_out_of_range"),
        ({"haemoglobin_g_l": 300}, "haemoglobin_g_l_out_of_range"),
        ({"collected_at": NOW + timedelta(hours=1)}, "future_collected_at"),
        ({"collected_at": datetime(2026, 12, 20, 10)}, "naive_datetime"),
        ({"session_id": "bad session"}, "invalid_session_id"),
    ],
)
def test_validate_donation_refuses_implausible_captures(
    overrides: dict[str, object], code: str
) -> None:
    with raises_code(code):
        validate_donation(_donation(**overrides), now=NOW)


@pytest.mark.parametrize(
    "donation_id", ["DON-1", "A", "bag_2026-001", "ZZZZZZ", "a1-b2_c3", "123456789"]
)
def test_label_round_trip(donation_id: str) -> None:
    label = format_label(donation_id)
    parsed = parse_label(label)
    assert parsed.donation_id == donation_id
    assert parsed.check == label_check(donation_id)
    assert parsed.is_valid
    assert verify_label(label)
    assert require_valid_label(label) == parsed
    assert len(label) == len(donation_id) + 3


def test_label_check_detects_single_character_corruption() -> None:
    label = format_label("DON-1042")
    for position in range(len("DON-1042")):
        original = label[position]
        replacement = "X" if original != "X" else "Y"
        corrupted = label[:position] + replacement + label[position + 1 :]
        assert not verify_label(corrupted), corrupted
    flipped_check = label[:-1] + ("0" if label[-1] != "0" else "1")
    assert not verify_label(flipped_check)
    with raises_code("label_check_mismatch"):
        require_valid_label(flipped_check)


@pytest.mark.parametrize(
    "label",
    ["", "DON-1", "-AB", "DON-1-a!", "DON 1-AB", "DON-1-ABC", "DON-1-A"],
)
def test_malformed_labels_are_refused(label: str) -> None:
    with raises_code("malformed_label"):
        parse_label(label)


def test_label_check_is_case_sensitive() -> None:
    assert label_check("don-1") != label_check("DON-1")
    assert not verify_label("DON1-AB")
    assert DonationType.parse("platelet-apheresis") is PLATELET
    assert DonationKind.parse("platelets") is DonationKind.PLATELETS
    with raises_code("unknown_donation_type"):
        DonationType.parse("serum")
