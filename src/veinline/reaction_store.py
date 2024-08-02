"""Persistence for adverse donor reactions."""

from __future__ import annotations

from datetime import datetime

from veinline.donation_store import get_donation
from veinline.failures import block, reject
from veinline.reactions import DonorReaction, validate_reaction
from veinline.records import from_row, render_values
from veinline.repository import (
    audit,
    chosen,
    fetch,
    insert,
    mutation,
    page,
    require_new,
    update,
)
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import validate_page


def get_reaction(store: Store, reaction_id: str) -> DonorReaction:
    row = fetch(store, "donor_reactions", reaction_id, "reaction_not_found")
    return from_row(DonorReaction, row)


@mutation
def record_reaction(
    store: Store, reaction: DonorReaction, *, actor: str, now: datetime | None = None
) -> DonorReaction:
    cleaned = validate_reaction(reaction, now=now or utc_now())
    store.get_donor(cleaned.donor_id)
    if cleaned.donation_id is not None:
        donation = get_donation(store, cleaned.donation_id)
        if donation.donor_id != cleaned.donor_id:
            block(
                f"donation {cleaned.donation_id} belongs to {donation.donor_id}",
                "reaction_donation_mismatch",
            )
    require_new(store, "donor_reactions", cleaned.reaction_id, "duplicate_reaction")
    insert(
        store,
        "donor_reactions",
        render_values(cleaned, storage=True),
    )
    detail = f"{cleaned.reaction_type.value} {cleaned.severity.value}"
    audit(store, actor, "reaction.record", cleaned.reaction_id, detail)
    return get_reaction(store, cleaned.reaction_id)


def list_reactions(
    store: Store,
    donor_id: str | None = None,
    donation_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[DonorReaction, ...]:
    candidates: list[tuple[str, object]] = [
        ("donor_id = ?", donor_id),
        ("donation_id = ?", donation_id),
    ]
    reaction_rows = page(
        store, "donor_reactions", chosen(candidates), "occurred_at, reaction_id", (limit, offset)
    )
    return tuple(from_row(DonorReaction, row) for row in reaction_rows)


@mutation
def resolve_reaction(
    store: Store, reaction_id: str, *, resolved_at: datetime, actor: str, follow_up_notes: str = ""
) -> DonorReaction:
    """Mark a reaction resolved, appending any follow-up notes."""
    current = get_reaction(store, reaction_id)
    if current.is_resolved:
        block(f"reaction {reaction_id} is already resolved", "reaction_already_resolved")
    if resolved_at.tzinfo is None:
        reject("resolved_at must carry a timezone", "naive_datetime")
    if resolved_at < current.occurred_at:
        reject("resolved_at cannot be before occurred_at", "resolved_before_occurred")
    notes = current.follow_up_notes
    extra = follow_up_notes.strip()
    if extra:
        notes = f"{notes}; {extra}" if notes else extra
    update(
        store,
        "donor_reactions",
        reaction_id,
        {"resolved_at": format_datetime(resolved_at), "follow_up_notes": notes},
    )
    audit(store, actor, "reaction.resolve", reaction_id, format_datetime(resolved_at))
    return get_reaction(store, reaction_id)


def open_follow_ups(store: Store, *, limit: int = 100) -> tuple[DonorReaction, ...]:
    """Unresolved reactions flagged for follow-up, plus severe ones."""
    rows = store.query(
        "SELECT * FROM donor_reactions WHERE resolved_at IS NULL"
        " AND (follow_up_required = 1 OR severity = 'severe')"
        " ORDER BY occurred_at, reaction_id LIMIT ?",
        (validate_page(limit, 0)[0],),
    )
    return tuple(from_row(DonorReaction, row) for row in rows)
