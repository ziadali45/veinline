"""Rare-blood search, thaw, and registry summary records.

Split from veinline.rare_blood_store, which keeps the store and
re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline import rare_blood as rb
from veinline.blood import BloodGroup


@dataclass(frozen=True)
class RareDonorHit:
    """One registry donor beside the facts a search ranks by."""

    registration: rb.RareDonorRegistration
    blood_group: BloodGroup  # donor group
    active: bool  # contactable and recruitable on the search date
    extra_negatives: int


@dataclass(frozen=True)
class RareSearchResult:
    """Donors and frozen units matching one antigen profile."""

    required_antigens: tuple[str, ...]  # profile searched
    donors: tuple[RareDonorHit, ...]
    frozen_units: tuple[rb.FrozenRareUnit, ...]

    @property
    def found(self) -> bool:
        return bool(self.donors or self.frozen_units)


@dataclass(frozen=True)
class ThawResult:
    """A thawed unit with its quality check and wash event."""

    unit: rb.FrozenRareUnit
    check: rb.ThawWashCheck
    event: rb.RareUnitEvent


@dataclass(frozen=True)
class PhenotypeCount:
    code: rb.RarePhenotypeCode
    donors: int
    frozen_units: int


@dataclass(frozen=True)
class RegistrySummary:
    """Rare programme totals; thaw rates exact, None when unmeasured."""

    registered_donors: int
    active_donors: int  # contactable and recruitable
    international_consent_donors: int
    by_phenotype: tuple[PhenotypeCount, ...]
    frozen_units: int
    thawed_units: int
    shipped_units: int
    discarded_units: int
    expired_frozen_units: int
    open_requests: int
    overdue_open_requests: int
    fulfilled_requests: int
    thaw_checks: int
    thaw_pass_rate: Fraction | None
    mean_recovery_pct: Fraction | None

    @property
    def action_needed(self) -> bool:
        return bool(self.expired_frozen_units or self.overdue_open_requests)


