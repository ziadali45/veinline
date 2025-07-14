"""Blood wastage: why units are lost, how often, and at what cost.

Each loss is recorded with a root-cause reason, separating losses
the service can prevent from losses it cannot. Rates are exact
``Fraction`` shares of resolved units (wasted over wasted plus
issued); costs are integer minor units. No resolved units means
rate ``None``, never zero: no evidence is not success.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.billing import require_minor_units
from veinline.blood import BloodGroup, ComponentType
from veinline.failures import reject
from veinline.forecasting import checked_units
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    parse_enum,
    require_identifier,
    require_int_range,
    require_optional_identifier,
)


class ReasonCategory(ParseableEnum):
    """The family a root cause belongs to, for Pareto roll-up."""

    EXPIRY = "expiry"
    COLD_CHAIN = "cold_chain"
    HANDLING = "handling"
    CLINICAL = "clinical"
    QUALITY = "quality"
    ADMINISTRATIVE = "administrative"


class WastageReason(ParseableEnum):
    """Why one unit was wasted; the root cause, not the outcome.

    ``expired`` is a unit that reached its expiry unused.
    ``outdated_stock`` is younger than expiry but too old for the
    clinical use it was held for (a neonatal unit past its fresh
    window, say) -- a stock-rotation failure, not a calendar one.
    ``clinical_discard`` is a unit sent out in good faith and
    discarded by the clinical team (spiked and unused, patient
    deteriorated); ``broken`` is physical damage in handling.
    """

    EXPIRED = "expired"
    OUTDATED_STOCK = "outdated_stock"
    TEMPERATURE_EXCURSION = "temperature_excursion"
    TRANSPORT_FAILURE = "transport_failure"
    BROKEN = "broken"
    CLINICAL_DISCARD = "clinical_discard"
    REACTIVE_TEST = "reactive_test"
    QUALITY_FAILURE = "quality_failure"
    LABELLING_ERROR = "labelling_error"
    OTHER = "other"

    @classmethod
    def parse(cls, text: str) -> WastageReason:
        return parse_enum(cls, text, field="reason")

    @property
    def category(self) -> ReasonCategory:
        return _REASON_FACTS[self][0]

    @property
    def avoidable(self) -> bool:
        """True when better stock or process control prevents it.

        Reactive and quality failures are the testing system doing
        its job, and a clinical discard follows a clinical decision
        the service does not own; the rest are service losses.
        ``other`` counts avoidable until explained otherwise, so an
        unexplained loss never flatters the avoidable share.
        """
        return _REASON_FACTS[self][1]


_REASON_FACTS: dict[WastageReason, tuple[ReasonCategory, bool]] = {
    WastageReason.EXPIRED: (ReasonCategory.EXPIRY, True),
    WastageReason.OUTDATED_STOCK: (ReasonCategory.EXPIRY, True),
    WastageReason.TEMPERATURE_EXCURSION: (ReasonCategory.COLD_CHAIN, True),
    WastageReason.TRANSPORT_FAILURE: (ReasonCategory.COLD_CHAIN, True),
    WastageReason.BROKEN: (ReasonCategory.HANDLING, True),
    WastageReason.CLINICAL_DISCARD: (ReasonCategory.CLINICAL, False),
    WastageReason.REACTIVE_TEST: (ReasonCategory.QUALITY, False),
    WastageReason.QUALITY_FAILURE: (ReasonCategory.QUALITY, False),
    WastageReason.LABELLING_ERROR: (ReasonCategory.ADMINISTRATIVE, True),
    WastageReason.OTHER: (ReasonCategory.ADMINISTRATIVE, True),
}

# Replacement cost per wasted unit when the operator does not state
# one, in minor units: collection, testing, and preparation rolled
# into one service-policy figure per component. Platelets carry the
# apheresis session; cryoprecipitate is a small pooled fraction.
DEFAULT_UNIT_COST_MINOR: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 12_000,
    ComponentType.RED_CELLS: 15_000,
    ComponentType.PLASMA: 9_000,
    ComponentType.PLATELETS: 35_000,
    ComponentType.CRYOPRECIPITATE: 6_000,
}

MAX_WASTED_VOLUME_ML = 2_000


@dataclass(frozen=True)
class WastageEvent:
    """One unit lost, mirroring its stored row.

    Component, group, volume, and site are copied from the unit at
    recording time: the event must still describe the loss after
    the unit row moves on, and a site rate must not change because
    a location was renamed. ``location_id`` is the site the unit
    was wasted at, or ``None`` when it was not in a tracked store.
    """

    event_id: str
    unit_id: str
    component_type: ComponentType
    blood_group: BloodGroup
    location_id: str | None
    reason: WastageReason
    wasted_at: datetime
    recorded_by: str
    volume_ml: int
    unit_cost_minor: int
    notes: str = ""

    @property
    def category(self) -> ReasonCategory:
        return self.reason.category

    @property
    def avoidable(self) -> bool:
        return self.reason.avoidable


def validate_wastage_event(event: WastageEvent) -> WastageEvent:
    """Return the event cleaned, refusing unexplained ``other``."""
    require_aware(event.wasted_at, message="wasted_at must carry a timezone")
    notes = event.notes.strip()
    if event.reason is WastageReason.OTHER and not notes:
        reject("wastage reason 'other' requires explanatory notes",
               "wastage_notes_required")
    return replace(
        event,
        event_id=require_identifier(event.event_id, "event_id"),
        unit_id=require_identifier(event.unit_id, "unit_id"),
        location_id=require_optional_identifier(event.location_id, "location_id"),
        recorded_by=require_identifier(event.recorded_by, "recorded_by"),
        volume_ml=require_int_range(event.volume_ml, "volume_ml", minimum=1,
                                    maximum=MAX_WASTED_VOLUME_ML),
        unit_cost_minor=require_minor_units(event.unit_cost_minor, "unit_cost_minor"),
        notes=notes)


def wastage_share(*, wasted: int, issued: int) -> Fraction | None:
    """Exact share of resolved units wasted; ``None`` if none resolved.

    Resolved means the unit left stock one way or the other --
    issued to a hospital or wasted -- so the share is in [0, 1]
    and comparable across components, groups, sites, and periods.
    """
    checked_units(wasted, "wasted")
    checked_units(issued, "issued")
    resolved = wasted + issued
    return None if resolved == 0 else Fraction(wasted, resolved)


@dataclass(frozen=True)
class RateCell:
    """Wasted against issued for one slice of the service.

    ``dimension`` names the slicing (component, group, site,
    period, or overall) and ``key`` the slice within it, so one
    shape carries every breakdown a summary reports.
    """

    dimension: str
    key: str
    wasted: int
    issued: int
    cost_minor: int = 0

    @property
    def resolved(self) -> int:
        return self.wasted + self.issued

    @property
    def rate(self) -> Fraction | None:
        return wastage_share(wasted=self.wasted, issued=self.issued)

    @property
    def mean_cost_minor(self) -> Fraction | None:
        """Exact mean cost per wasted unit; ``None`` when none wasted."""
        return None if self.wasted == 0 else Fraction(self.cost_minor, self.wasted)
