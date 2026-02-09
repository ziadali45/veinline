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
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from math import ceil

from veinline.blood import BloodGroup
from veinline.failures import block, reject
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype, classify_rare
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



@dataclass(frozen=True)
class PanelCoverage:
    """Per-antigen coverage of the whole roster against targets."""

    as_of: date
    targets: PanelTargets
    by_antigen: tuple[AntigenPanelCoverage, ...]

    @property
    def panel_size(self) -> int:
        return self.by_antigen[0].panel_size if self.by_antigen else 0

    @property
    def panel_shortfall(self) -> int:
        return max(0, self.targets.panel_size - self.panel_size)

    @property
    def below_target(self) -> tuple[str, ...]:
        return tuple(row.antigen for row in self.by_antigen if not row.meets_target)

    @property
    def recruitment_need(self) -> int | None:
        """Typing volume covering every shortfall and the size gap.

        One recruit typed for the whole panel can close several
        antigen gaps at once, so the need is the largest single
        requirement, never their sum. Null when any shortfall
        antigen has no observed negative to yield from.
        """
        needs = [row.recruitment_need for row in self.by_antigen]
        if any(need is None for need in needs):
            return None
        return max([self.panel_shortfall, *(need or 0 for need in needs)])

    @property
    def meets_target(self) -> bool:
        return not self.panel_shortfall and not self.below_target

    @property
    def reason_codes(self) -> tuple[str, ...]:
        codes = []
        if self.panel_shortfall:
            codes.append("panel_below_size_target")
        if self.below_target:
            codes.append("antigen_coverage_below_target")
        if self.recruitment_need is None:
            codes.append("targeted_recruitment_required")
        return tuple(codes)


def panel_coverage(members: tuple[PanelMember, ...], as_of: date,
                   targets: PanelTargets) -> PanelCoverage:
    """Judge every panel antigen over the same roster snapshot."""
    checked = validate_targets(targets)
    rows = tuple(AntigenPanelCoverage(
        antigen=name, panel_size=len(members),
        typed_donors=sum(name in m.negative_antigens or name in m.positive_antigens
                         for m in members),
        negative_donors=sum(name in m.negative_antigens for m in members),
        negative_target=checked.negative_per_antigen,
        typed_share_target=checked.typed_share) for name in ANTIGEN_ORDER)
    return PanelCoverage(as_of=as_of, targets=checked, by_antigen=rows)


def _attainment(rate: Fraction | None, target: Fraction) -> Fraction:
    """Rate against its target, capped at one; no rate scores zero."""
    return Fraction(0) if rate is None else min(rate / target, Fraction(1))


@dataclass(frozen=True)
class SearchReadiness:
    """Weighted exact readiness of the panel for a search."""

    antigen_attainment: Fraction
    panel_size_attainment: Fraction
    activity_attainment: Fraction
    retention_attainment: Fraction
    target: Fraction

    @property
    def score(self) -> Fraction:
        parts = {"antigen": self.antigen_attainment,
                 "panel_size": self.panel_size_attainment,
                 "activity": self.activity_attainment,
                 "retention": self.retention_attainment}
        return sum((READINESS_WEIGHTS[name] * value for name, value in parts.items()),
                   Fraction(0))

    @property
    def band(self) -> str:
        if self.score >= self.target:
            return "ready"
        return "watch" if self.score >= Fraction(3, 5) else "not_ready"

    @property
    def meets_target(self) -> bool:
        return self.score >= self.target



@dataclass(frozen=True)
class PanelSummary:
    """Roster health: retention, activity, depth, and readiness."""

    as_of: date
    targets: PanelTargets
    panel_size: int
    recruitable_donors: int
    active_donors: int
    retained_donors: int
    never_donated_donors: int
    recent_donations: int
    extensively_typed_donors: int
    rare_donors: int
    mean_typed_antigens: Fraction | None
    mean_negative_antigens: Fraction | None
    mean_days_since_last_donation: Fraction | None
    by_blood_group: tuple[tuple[str, int], ...]
    coverage: PanelCoverage
    readiness: SearchReadiness

    @property
    def retention_rate(self) -> Fraction | None:
        return _share(self.retained_donors, self.panel_size)

    @property
    def activity_rate(self) -> Fraction | None:
        return _share(self.active_donors, self.panel_size)

    @property
    def recruitable_rate(self) -> Fraction | None:
        return _share(self.recruitable_donors, self.panel_size)

    @property
    def donations_per_member(self) -> Fraction | None:
        return _share(self.recent_donations, self.panel_size)

    @property
    def meets_target(self) -> bool:
        return self.coverage.meets_target and self.readiness.meets_target

    @property
    def reason_codes(self) -> tuple[str, ...]:
        codes = list(self.coverage.reason_codes)
        if not self.readiness.meets_target:
            codes.append("search_readiness_below_target")
        return tuple(codes)


def _rare(member: PanelMember, as_of: date) -> bool:
    phenotype = DonorPhenotype(donor_id=member.donor_id,
                               negative_antigens=member.negative_antigens,
                               positive_antigens=member.positive_antigens,
                               tested_at=_midnight(as_of), bombay=member.bombay)
    return classify_rare(phenotype).is_rare


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def panel_summary(members: tuple[PanelMember, ...], as_of: date,
                  targets: PanelTargets) -> PanelSummary:
    """Summarise the roster; every rate exact, empty stays null."""
    checked = validate_targets(targets)
    window = checked.activity_window_days
    coverage = panel_coverage(members, as_of, checked)
    size = len(members)
    active = sum(1 for m in members if m.recent_donations > 0)
    retained = sum(1 for m in members if m.retained_on(as_of, window))
    antigen_depth = sum(
        (min(Fraction(row.negative_donors, checked.negative_per_antigen),
             Fraction(1)) if checked.negative_per_antigen else Fraction(1)
         for row in coverage.by_antigen), Fraction(0)) / len(ANTIGEN_ORDER)
    readiness = SearchReadiness(
        antigen_attainment=antigen_depth,
        panel_size_attainment=_attainment(_share(size, checked.panel_size),
                                          Fraction(1)),
        activity_attainment=_attainment(_share(active, size),
                                        checked.activity_share),
        retention_attainment=_attainment(_share(retained, size),
                                         checked.retention_share),
        target=checked.readiness)
    gaps = [(as_of - m.last_donation_on).days for m in members
            if m.last_donation_on is not None]
    return PanelSummary(
        as_of=as_of, targets=checked, panel_size=size,
        recruitable_donors=sum(1 for m in members if m.recruitable_on(as_of)),
        active_donors=active, retained_donors=retained,
        never_donated_donors=sum(1 for m in members if not m.total_donations),
        recent_donations=sum(m.recent_donations for m in members),
        extensively_typed_donors=sum(1 for m in members if m.extensively_typed),
        rare_donors=sum(1 for m in members if _rare(m, as_of)),
        mean_typed_antigens=_share(sum(m.typed_count for m in members), size),
        mean_negative_antigens=_share(
            sum(len(m.negative_antigens) for m in members), size),
        mean_days_since_last_donation=_share(sum(gaps), len(gaps)),
        by_blood_group=tuple((group.value, sum(1 for m in members
                                                if m.blood_group is group))
                              for group in BloodGroup),
        coverage=coverage, readiness=readiness)


def membership_from_phenotype(phenotype: DonorPhenotype, enrolled_on: date,
                              *, actor: str, notes: str = "") -> PanelMembership:
    """Membership row freezing the phenotype depth at enrolment."""
    return validate_membership(PanelMembership(
        donor_id=phenotype.donor_id, enrolled_on=enrolled_on,
        typed_count_at_enrolment=len(phenotype.typed_antigens),
        negative_count_at_enrolment=len(phenotype.negative_antigens),
        actor=actor, notes=notes))

