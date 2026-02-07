"""Typed donor panel management: coverage, targets, readiness.

Phenotyping says what one donor lacks; the rare registry says who
is unusual. The panel is the managed middle: a standing roster of
extensively typed donors kept large and active enough that an
antigen-negative search usually succeeds from the roster alone.
This module judges that roster -- per-antigen typed and negative
coverage as exact fractions, shortfalls against panel-size and
per-antigen targets, the recruitment volume those shortfalls
imply at the panel's own observed yield, retention and activity,
and one weighted search-readiness score. Untyped is never counted
as negative, and an empty panel reports exact zeroes with null
rates rather than dividing by nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from math import ceil

from veinline.blood import BloodGroup
from veinline.failures import block, reject
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype
from veinline.records import Noted
from veinline.validation import (
    cleaned_record,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

# Half the 16-antigen panel typed is the enrolment floor: below it a
# donor adds a name to the roster without adding search depth.
MIN_TYPED_ANTIGENS = 8
# Twelve or more typed antigens counts as extensively typed.
EXTENSIVE_TYPED_COUNT = 12
# Readiness weights, summing to exactly one: antigen depth carries
# half the score because it is what a search actually consumes.
READINESS_WEIGHTS = {"antigen": Fraction(1, 2), "panel_size": Fraction(1, 5),
                     "activity": Fraction(3, 20), "retention": Fraction(3, 20)}


@dataclass(frozen=True)
class PanelTargets:
    """What the panel is managed towards; every share is exact."""

    panel_size: int = 200
    negative_per_antigen: int = 10
    typed_share: Fraction = Fraction(9, 10)
    readiness: Fraction = Fraction(4, 5)
    activity_share: Fraction = Fraction(1, 2)
    retention_share: Fraction = Fraction(9, 10)
    activity_window_days: int = 365


def validate_targets(targets: PanelTargets) -> PanelTargets:
    """Refuse targets no panel could be judged against."""
    require_int_range(targets.panel_size, "panel_size_target", minimum=1,
                      maximum=1_000_000)
    require_int_range(targets.negative_per_antigen, "negative_target",
                      minimum=0, maximum=1_000_000)
    require_int_range(targets.activity_window_days, "activity_window_days",
                      minimum=30, maximum=3650)
    for field in ("typed_share", "readiness", "activity_share", "retention_share"):
        require_exact_in_band(getattr(targets, field), f"{field}_target",
                              (Fraction(0), Fraction(1)))
        if getattr(targets, field) == 0:
            reject(f"{field} target must be above zero", f"implausible_{field}_target")
    return targets


@dataclass(frozen=True)
class PanelMembership(Noted):
    """One donor's enrolment, freezing typing depth at joining."""

    donor_id: str
    enrolled_on: date
    typed_count_at_enrolment: int
    negative_count_at_enrolment: int
    actor: str


def validate_membership(membership: PanelMembership) -> PanelMembership:
    checked = cleaned_record(membership, donor_id=require_identifier,
                             actor=(require_text, "actor"))
    require_int_range(checked.typed_count_at_enrolment, "typed_count",
                      minimum=0, maximum=len(ANTIGEN_ORDER))
    require_int_range(checked.negative_count_at_enrolment, "negative_count",
                      minimum=0, maximum=checked.typed_count_at_enrolment)
    return checked


def require_panel_qualification(phenotype: DonorPhenotype, *,
                                permanently_deferred: bool) -> None:
    """Refuse enrolment that would pad the roster without depth."""
    if permanently_deferred:
        block(f"donor {phenotype.donor_id} is permanently deferred and cannot "
              "join the typed panel", "panel_donor_permanently_deferred")
    typed = len(phenotype.typed_antigens)
    if typed < MIN_TYPED_ANTIGENS:
        block(f"donor {phenotype.donor_id} is typed for {typed} antigens; panel "
              f"enrolment needs at least {MIN_TYPED_ANTIGENS}",
              "panel_donor_under_typed")


@dataclass(frozen=True)
class PanelMember:
    """One roster member as reports judge them on a given day.

    Donation counts are already windowed by the store: ``recent``
    counts donations inside the activity window ending on the
    as-of day, ``total`` every donation up to that day.
    """

    donor_id: str
    blood_group: BloodGroup
    negative_antigens: tuple[str, ...]
    positive_antigens: tuple[str, ...]
    enrolled_on: date
    permanently_deferred: bool = False
    deferred_until: date | None = None
    last_donation_on: date | None = None
    recent_donations: int = 0
    total_donations: int = 0
    bombay: bool = False

    @property
    def typed_count(self) -> int:
        return len(set(self.negative_antigens) | set(self.positive_antigens))

    @property
    def extensively_typed(self) -> bool:
        return self.typed_count >= EXTENSIVE_TYPED_COUNT

    def recruitable_on(self, day: date) -> bool:
        if self.permanently_deferred:
            return False
        return self.deferred_until is None or self.deferred_until <= day

    def retained_on(self, day: date, window_days: int) -> bool:
        """Still the panel's donor: recruitable and not lapsed.

        A member who joined inside the window is retained even
        before their first panel donation; one whose last donation
        predates the window and who joined before it has lapsed.
        """
        if not self.recruitable_on(day):
            return False
        horizon = day - timedelta(days=window_days)
        if self.enrolled_on > horizon:
            return True
        return self.last_donation_on is not None and self.last_donation_on > horizon


def _share(part: int, whole: int) -> Fraction | None:
    return Fraction(part, whole) if whole else None


@dataclass(frozen=True)
class AntigenPanelCoverage:
    """Typed and negative depth for one antigen across the panel."""

    antigen: str
    panel_size: int
    typed_donors: int
    negative_donors: int
    negative_target: int
    typed_share_target: Fraction

    @property
    def typed_share(self) -> Fraction | None:
        return _share(self.typed_donors, self.panel_size)

    @property
    def negative_share_of_typed(self) -> Fraction | None:
        """Observed yield: negatives among those actually typed."""
        return _share(self.negative_donors, self.typed_donors)

    @property
    def negative_share_of_panel(self) -> Fraction | None:
        return _share(self.negative_donors, self.panel_size)

    @property
    def shortfall(self) -> int:
        return max(0, self.negative_target - self.negative_donors)

    @property
    def recruitment_need(self) -> int | None:
        """Donors to type for the shortfall at observed yield.

        Exact ceiling of shortfall over yield. With no observed
        negative the yield is unknown, so the need is null --
        targeted recruitment, not a fabricated volume.
        """
        if not self.shortfall:
            return 0
        if not self.negative_donors:
            return None
        return ceil(Fraction(self.shortfall * self.typed_donors,
                             self.negative_donors))

    @property
    def meets_target(self) -> bool:
        share = self.typed_share
        return not self.shortfall and share is not None \
            and share >= self.typed_share_target


