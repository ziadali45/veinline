"""Donation release evaluation and lookback window selection.

Release is decided from the whole panel at once: every required test
must be resolved, grouping must be concordant, and an identified
antibody must carry its specificity. A confirmed positive infectious
marker is not merely blocking, it means the donation must be
discarded and prior donations from the donor looked back over.

Blocking reasons carry a stable ``code`` plus the ``test_code`` they
belong to (``None`` for donation-level reasons), so callers never have
to parse a combined string.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from veinline.errors import ValidationError
from veinline.test_algorithm import Interpretation, InterpretationStatus
from veinline.testing import OPTIONAL_TESTS, TestCategory, TestCode, required_panel

DONATION_STATUSES: tuple[str, ...] = ("collected", "quarantined", "released", "discarded")
COMPONENT_STATUSES: tuple[str, ...] = (
    "quarantined",
    "available",
    "discarded",
    "expired",
    "pooled",
    "split",
)

# Lookback reaches back to the donor's last confirmed-negative
# donation for the marker, but never more than a year before the
# triggering donation was collected.
LOOKBACK_CAP_DAYS = 365


@dataclass(frozen=True)
class BlockingReason:
    code: str
    test_code: TestCode | None
    message: str


@dataclass(frozen=True)
class ReleaseEvaluation:
    releasable: bool
    blocking: tuple[BlockingReason, ...]
    must_discard: bool
    required: tuple[TestCode, ...]
    resolved: tuple[TestCode, ...]

    @property
    def blocking_codes(self) -> tuple[str, ...]:
        return tuple(reason.code for reason in self.blocking)


# Status -> (blocking code, message template). Confirmed negative and
# an identified antibody (confirmed positive, antibody category) are
# absent: neither blocks release. Restricting plasma-rich components
# from antibody-positive donations is a component-area decision.
_BLOCKING: dict[InterpretationStatus, tuple[str, str]] = {
    InterpretationStatus.NOT_STARTED: ("test_missing", "{code} has not been performed"),
    InterpretationStatus.INVALID_REPEAT_REQUIRED: (
        "test_invalid_repeat_required",
        "{code} has only invalid results and must be repeated",
    ),
    InterpretationStatus.PENDING_REPEAT: (
        "test_pending_repeat",
        "{code} is awaiting duplicate repeat results",
    ),
    InterpretationStatus.PENDING_CONFIRMATORY: (
        "test_pending_confirmatory",
        "{code} is awaiting a confirmatory result",
    ),
    InterpretationStatus.UNRESOLVED_DISCREPANCY: (
        "grouping_discrepancy",
        "laboratory group disagrees with the donation label and is unresolved",
    ),
    InterpretationStatus.ANTIBODY_IDENTIFICATION_PENDING: (
        "antibody_identification_pending",
        "confirmed antibody has no recorded specificity",
    ),
    InterpretationStatus.CONFIRMED_POSITIVE: (
        "test_confirmed_positive",
        "{code} is confirmed positive",
    ),
}


def _test_blocking(interpretation: Interpretation) -> BlockingReason | None:
    if (
        interpretation.status is InterpretationStatus.CONFIRMED_POSITIVE
        and interpretation.test_code.category is TestCategory.ANTIBODY
    ):
        return None
    entry = _BLOCKING.get(interpretation.status)
    if entry is None:
        return None
    code, template = entry
    return BlockingReason(
        code, interpretation.test_code, template.format(code=interpretation.test_code.value)
    )


def evaluate_release(
    *,
    donation_status: str,
    donation_type: str,
    interpretations: Mapping[TestCode, Interpretation],
    malaria_flagged: bool = False,
) -> ReleaseEvaluation:
    """Decide whether a donation may move to ``released``.

    Optional tests absent from ``interpretations`` are ignored, but an
    optional test that was started must resolve like a required one:
    ordering malaria testing makes its answer part of the release
    decision. A released donation reports ``already_released`` and a
    discarded one ``donation_discarded`` rather than re-litigating the
    panel, so panel views of finished donations stay truthful.
    """
    if donation_status not in DONATION_STATUSES:
        raise ValidationError(
            f"unknown donation status {donation_status!r}", code="unknown_donation_status"
        )
    required = required_panel(donation_type, malaria_flagged=malaria_flagged)
    considered = list(required)
    considered.extend(
        code for code in OPTIONAL_TESTS if code in interpretations and code not in considered
    )
    blocking: list[BlockingReason] = []
    if donation_status == "released":
        blocking.append(
            BlockingReason("already_released", None, "donation has already been released")
        )
    elif donation_status == "discarded":
        blocking.append(BlockingReason("donation_discarded", None, "donation has been discarded"))
    resolved: list[TestCode] = []
    must_discard = donation_status == "discarded"
    for code in considered:
        interpretation = interpretations.get(code)
        if interpretation is None:
            interpretation = Interpretation(code, InterpretationStatus.NOT_STARTED)
        reason = _test_blocking(interpretation)
        if reason is None:
            resolved.append(code)
        else:
            blocking.append(reason)
            if reason.code == "test_confirmed_positive":
                must_discard = True
    return ReleaseEvaluation(
        releasable=not blocking,
        blocking=tuple(blocking),
        must_discard=must_discard,
        required=tuple(considered),
        resolved=tuple(resolved),
    )


@dataclass(frozen=True)
class PriorDonation:
    """A previous donation from the trigger donor, for lookback."""

    donation_id: str
    collected_at: datetime
    status: str
    marker_status: InterpretationStatus | None = None

    @property
    def priority(self) -> str:
        # Already-released donations may have reached recipients, so
        # they are worked first; priority is derived, never stored.
        return "high" if self.status == "released" else "standard"


def lookback_window_start(
    trigger_collected_at: datetime, last_confirmed_negative_at: datetime | None
) -> datetime:
    """Earliest collection moment still inside the lookback window."""
    cap_start = trigger_collected_at - timedelta(days=LOOKBACK_CAP_DAYS)
    if last_confirmed_negative_at is None:
        return cap_start
    return max(cap_start, last_confirmed_negative_at)


def select_lookback_priors(
    priors: Iterable[PriorDonation],
    *,
    trigger_collected_at: datetime,
    last_confirmed_negative_at: datetime | None,
) -> tuple[PriorDonation, ...]:
    """Prior donations needing a lookback case for one marker.

    A prior donation is included when it was collected strictly before
    the trigger, no earlier than 365 days before it (that boundary day
    is included), and strictly after the donor's last
    confirmed-negative donation for the marker (that donation itself
    tested negative, so it needs no case). Discarded priors hold no
    components at risk, and priors already confirmed positive for the
    marker triggered their own lookback, so both are excluded.
    Released priors sort first, then oldest collection first.
    """
    cap_start = trigger_collected_at - timedelta(days=LOOKBACK_CAP_DAYS)
    selected = [
        prior
        for prior in priors
        if prior.collected_at < trigger_collected_at
        and prior.collected_at >= cap_start
        and (last_confirmed_negative_at is None or prior.collected_at > last_confirmed_negative_at)
        and prior.status != "discarded"
        and prior.marker_status is not InterpretationStatus.CONFIRMED_POSITIVE
    ]
    return tuple(
        sorted(
            selected,
            key=lambda prior: (prior.priority != "high", prior.collected_at, prior.donation_id),
        )
    )
