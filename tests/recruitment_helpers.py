"""Shared factories for recruitment domain, store, and CLI tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from conftest import ACTOR, NOW
from veinline.blood import BloodGroup, ComponentType
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import DonorPhenotype
from veinline.recruitment import Campaign, ContactChannel, Invitation, InvitationStatus
from veinline.store import Store


def make_campaign(campaign_id: str = "CAMP-1", **changes: object) -> Campaign:
    record = Campaign(campaign_id, "Winter O- drive", ComponentType.RED_CELLS,
                      BloodGroup.O_NEG, (), date(2027, 1, 4), date(2027, 1, 31), 40)
    return replace(record, **changes)  # type: ignore[arg-type]


def make_invitation(donor_id: str = "D-1", **changes: object) -> Invitation:
    record = Invitation("CAMP-1", donor_id, ContactChannel.EMAIL,
                        InvitationStatus.INVITED, NOW)
    return replace(record, **changes)  # type: ignore[arg-type]


def record_typing(store: Store, donor_id: str, negative: tuple[str, ...],
                  positive: tuple[str, ...]) -> None:
    """Record one donor phenotype panel through the real store."""
    PhenotypeStore(store).record_phenotype(
        DonorPhenotype(donor_id, negative, positive, NOW), actor=ACTOR)
