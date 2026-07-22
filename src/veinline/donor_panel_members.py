"""Rare donor panel targets, membership, and member standing.

Split from veinline.donor_panel, which keeps coverage, readiness,
and summary and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.failures import block, reject
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype
from veinline.records import Noted
from veinline.validation import require_exact_in_band, require_identifier, require_int_range

# Half the 16-antigen panel typed is the enrolment floor: below it a
# donor adds a name to the roster without adding search depth.
MIN_TYPED_ANTIGENS = 8


# Twelve or more typed antigens counts as extensively typed.
EXTENSIVE_TYPED_COUNT = 12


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
    if not membership.actor.strip():
        reject("actor must not be blank", "blank_actor")
    checked = replace(membership,
                      donor_id=require_identifier(membership.donor_id, "donor_id"),
                      actor=membership.actor.strip(), notes=membership.notes.strip())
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

    phenotype: DonorPhenotype
    blood_group: BloodGroup
    enrolled_on: date
    permanently_deferred: bool = False
    deferred_until: date | None = None
    last_donation_on: date | None = None
    recent_donations: int = 0
    total_donations: int = 0

    @property
    def donor_id(self) -> str:
        return self.phenotype.donor_id

    @property
    def negative_antigens(self) -> tuple[str, ...]:
        return self.phenotype.negative_antigens

    @property
    def typed_count(self) -> int:
        return len(self.phenotype.typed_antigens)

    @property
    def extensively_typed(self) -> bool:
        return self.typed_count >= EXTENSIVE_TYPED_COUNT

    def recruitable_on(self, day: date) -> bool:
        return not self.permanently_deferred and (
            self.deferred_until is None or self.deferred_until <= day)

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


