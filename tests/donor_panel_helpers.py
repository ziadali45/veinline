"""Seeding for typed-panel store and CLI tests."""

from __future__ import annotations

from datetime import date, datetime, timezone

from conftest import ACTOR, TODAY, make_donor, seed_donation
from veinline.blood import BloodGroup
from veinline.donor_panel_store import DonorPanelStore
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import ANTIGEN_ORDER, DonorPhenotype
from veinline.store import Store

ENROLLED = date(2026, 12, 21)


def type_donor(store: Store, donor_id: str, negative: tuple[str, ...], *,
               group: BloodGroup = BloodGroup.O_NEG,
               typed: tuple[str, ...] = ANTIGEN_ORDER) -> None:
    """Register a donor typed for ``typed``, negative for ``negative``."""
    store.add_donor(make_donor(donor_id, group), actor=ACTOR, today=TODAY)
    PhenotypeStore(store).record_phenotype(DonorPhenotype(
        donor_id=donor_id, negative_antigens=negative,
        positive_antigens=tuple(name for name in typed if name not in negative),
        tested_at=datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)), actor=ACTOR)


def enrol_typed(store: Store, donor_id: str, negative: tuple[str, ...], *,
                group: BloodGroup = BloodGroup.O_NEG,
                enrolled_on: date = ENROLLED) -> None:
    type_donor(store, donor_id, negative, group=group)
    DonorPanelStore(store).enrol(donor_id, enrolled_on, actor=ACTOR)


def donate(store: Store, donor_id: str, donation_id: str, on: date) -> None:
    seed_donation(store, donation_id, donor_id=donor_id,
                  collected_at=datetime(on.year, on.month, on.day, 9, 30,
                                        tzinfo=timezone.utc))
