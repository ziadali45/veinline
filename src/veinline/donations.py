"""Donation types, volume policy, and the donation state machine.

A donation moves collected -> quarantined -> released or discarded,
and may be discarded straight from collected. Released and discarded
are terminal. Per-type policy carries the target and acceptable
volumes plus how the donation counts for eligibility assessment and
for interval tracking, so other areas read those rules from here
instead of re-deriving them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from veinline.blood import BloodGroup
from veinline.failures import block, reject
from veinline.labels import format_label
from veinline.validation import parse_enum, require_identifier, require_int_range, require_text

# Outside this band a haemoglobin reading is a data-entry error, not a
# donor result, so it is refused rather than assessed.
MIN_PLAUSIBLE_HAEMOGLOBIN_G_L = 50
MAX_PLAUSIBLE_HAEMOGLOBIN_G_L = 220


class DonationKind(Enum):
    """The two assessment kinds the eligibility policy understands."""

    WHOLE_BLOOD = "whole_blood"
    PLATELETS = "platelets"

    @classmethod
    def parse(cls, text: str) -> DonationKind:
        return parse_enum(cls, text, field="donation_kind")


class IntervalKind(Enum):
    """Which donation interval a collection resets, if any."""

    WHOLE_BLOOD = "whole_blood"
    PLATELET = "platelet"
    # Plasma apheresis removes no red cells or platelets, and the
    # eligibility policy sets no plasma interval, so it resets none.
    NONE = "none"


@dataclass(frozen=True)
class DonationTypePolicy:
    target_volume_ml: int
    min_acceptable_ml: int
    max_acceptable_ml: int
    # Wider than the acceptable band: an under- or over-volume
    # collection still happened and is recorded, but a volume outside
    # the recordable band is implausible and refused outright.
    min_recordable_ml: int
    max_recordable_ml: int
    eligibility_kind: DonationKind
    interval_kind: IntervalKind


class DonationType(Enum):
    WHOLE_BLOOD = "whole_blood"
    PLATELET_APHERESIS = "platelet_apheresis"
    PLASMA_APHERESIS = "plasma_apheresis"
    DOUBLE_RED_CELLS = "double_red_cells"

    @classmethod
    def parse(cls, text: str) -> DonationType:
        return parse_enum(cls, text, field="donation_type")

    @property
    def policy(self) -> DonationTypePolicy:
        return DONATION_TYPE_POLICIES[self]


DONATION_TYPE_POLICIES: dict[DonationType, DonationTypePolicy] = {
    DonationType.WHOLE_BLOOD: DonationTypePolicy(
        450, 405, 495, 100, 650, DonationKind.WHOLE_BLOOD, IntervalKind.WHOLE_BLOOD
    ),
    DonationType.PLATELET_APHERESIS: DonationTypePolicy(
        300, 200, 400, 50, 500, DonationKind.PLATELETS, IntervalKind.PLATELET
    ),
    DonationType.PLASMA_APHERESIS: DonationTypePolicy(
        650, 500, 800, 100, 1000, DonationKind.WHOLE_BLOOD, IntervalKind.NONE
    ),
    # Two red-cell units in one sitting: assessed and interval-tracked
    # as whole blood, since the red-cell loss is what the interval
    # protects against.
    DonationType.DOUBLE_RED_CELLS: DonationTypePolicy(
        400, 360, 440, 100, 550, DonationKind.WHOLE_BLOOD, IntervalKind.WHOLE_BLOOD
    ),
}


class VolumeClass(Enum):
    UNDER_VOLUME = "under_volume"
    ACCEPTABLE = "acceptable"
    OVER_VOLUME = "over_volume"


def classify_volume(donation_type: DonationType, volume_ml: int) -> VolumeClass:
    policy = donation_type.policy
    if volume_ml < policy.min_acceptable_ml:
        return VolumeClass.UNDER_VOLUME
    if volume_ml > policy.max_acceptable_ml:
        return VolumeClass.OVER_VOLUME
    return VolumeClass.ACCEPTABLE


def suitable_for_component_preparation(donation_type: DonationType, volume_ml: int) -> bool:
    """False for under-volume collections, notably whole blood.

    An under-volume whole-blood unit cannot yield components at the
    required volumes and anticoagulant ratio, so component
    preparation must refuse it; acceptable and over-volume units may
    proceed (over-volume is flagged by classification, not blocked).
    """
    return classify_volume(donation_type, volume_ml) is not VolumeClass.UNDER_VOLUME


def require_recordable_volume(donation_type: DonationType, volume_ml: int) -> int:
    policy = donation_type.policy
    return require_int_range(
        volume_ml, "volume_ml", minimum=policy.min_recordable_ml, maximum=policy.max_recordable_ml
    )


def require_plausible_haemoglobin(haemoglobin_g_l: int) -> int:
    return require_int_range(
        haemoglobin_g_l,
        "haemoglobin_g_l",
        minimum=MIN_PLAUSIBLE_HAEMOGLOBIN_G_L,
        maximum=MAX_PLAUSIBLE_HAEMOGLOBIN_G_L,
    )


class DonationStatus(Enum):
    COLLECTED = "collected"
    QUARANTINED = "quarantined"
    RELEASED = "released"
    DISCARDED = "discarded"

    @classmethod
    def parse(cls, text: str) -> DonationStatus:
        return parse_enum(cls, text, field="donation_status")

    @property
    def is_terminal(self) -> bool:
        return self in (DonationStatus.RELEASED, DonationStatus.DISCARDED)


DONATION_TRANSITIONS: dict[DonationStatus, frozenset[DonationStatus]] = {
    DonationStatus.COLLECTED: frozenset({DonationStatus.QUARANTINED, DonationStatus.DISCARDED}),
    DonationStatus.QUARANTINED: frozenset({DonationStatus.RELEASED, DonationStatus.DISCARDED}),
    DonationStatus.RELEASED: frozenset(),
    DonationStatus.DISCARDED: frozenset(),
}


def ensure_donation_transition(
    current: DonationStatus, target: DonationStatus, *, reason: str = ""
) -> str:
    """Guard a status move; returns the cleaned discard reason.

    Discarding always requires a recorded reason: a unit leaving the
    inventory without one breaks traceability.
    """
    if target not in DONATION_TRANSITIONS[current]:
        block(
            f"donation cannot move from {current.value} to {target.value}",
            "invalid_donation_transition",
        )
    if target is DonationStatus.DISCARDED:
        return require_text(reason, "discard_reason")
    return reason.strip()


@dataclass(frozen=True)
class Donation:
    donation_id: str
    donor_id: str
    donation_type: DonationType
    blood_group: BloodGroup
    collected_at: datetime
    volume_ml: int
    haemoglobin_g_l: int | None = None
    session_id: str | None = None
    status: DonationStatus = DonationStatus.COLLECTED
    eligibility_reason_codes: tuple[str, ...] = ()
    label_check: str = ""
    notes: str = ""

    @property
    def volume_class(self) -> VolumeClass:
        return classify_volume(self.donation_type, self.volume_ml)

    @property
    def label(self) -> str:
        return format_label(self.donation_id)

    @property
    def suitable_for_components(self) -> bool:
        return suitable_for_component_preparation(self.donation_type, self.volume_ml)


def validate_donation(donation: Donation, *, now: datetime) -> Donation:
    """Return a normalised donation, refusing implausible captures."""
    require_identifier(donation.donation_id, "donation_id")
    require_identifier(donation.donor_id, "donor_id")
    if donation.session_id is not None:
        require_identifier(donation.session_id, "session_id")
    require_recordable_volume(donation.donation_type, donation.volume_ml)
    if donation.haemoglobin_g_l is not None:
        require_plausible_haemoglobin(donation.haemoglobin_g_l)
    if donation.collected_at.tzinfo is None:
        reject("collected_at must carry a timezone", "naive_datetime")
    if donation.collected_at > now:
        reject(
            f"collected_at {donation.collected_at.isoformat()} is in the future",
            "future_collected_at",
        )
    return donation
