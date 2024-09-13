"""Persistence for adverse donor reactions."""

from __future__ import annotations

from datetime import datetime

from veinline.donation_store import DonationStore
from veinline.failures import block, reject
from veinline.reactions import DonorReaction, validate_reaction
from veinline.records import from_row
from veinline.repository import Repository
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import validate_page


class ReactionStore(Repository):
    """Donor reactions, composing donations for the ownership check."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._donations = DonationStore(store)

    def get_reaction(self, reaction_id: str) -> DonorReaction:
        return self._get("donor_reactions", reaction_id, "reaction_not_found", DonorReaction)

    def record_reaction(
        self, reaction: DonorReaction, *, actor: str, now: datetime | None = None
    ) -> DonorReaction:
        with self._write(actor) as recorder:
            cleaned = validate_reaction(reaction, now=now or utc_now())
            self._store.get_donor(cleaned.donor_id)
            if cleaned.donation_id is not None:
                donation = self._donations.get_donation(cleaned.donation_id)
                if donation.donor_id != cleaned.donor_id:
                    block(
                        f"donation {cleaned.donation_id} belongs to {donation.donor_id}",
                        "reaction_donation_mismatch",
                    )
            self._require_new("donor_reactions", cleaned.reaction_id, "duplicate_reaction")
            self._insert("donor_reactions", cleaned)
            detail = f"{cleaned.reaction_type.value} {cleaned.severity.value}"
            self._audit(recorder, "reaction.record", "reaction", cleaned.reaction_id, detail)
            return self.get_reaction(cleaned.reaction_id)

    def list_reactions(
        self,
        donor_id: str | None = None,
        donation_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[DonorReaction, ...]:
        return self._page(
            "donor_reactions",
            {"donor_id": donor_id, "donation_id": donation_id},
            "occurred_at, reaction_id",
            DonorReaction,
            limit=limit,
            offset=offset,
        )

    def resolve_reaction(
        self, reaction_id: str, *, resolved_at: datetime, actor: str, follow_up_notes: str = ""
    ) -> DonorReaction:
        """Mark a reaction resolved, appending any follow-up notes."""
        with self._write(actor) as resolver:
            current = self.get_reaction(reaction_id)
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
            self._update(
                "donor_reactions",
                reaction_id,
                {"resolved_at": format_datetime(resolved_at), "follow_up_notes": notes},
            )
            self._audit(
                resolver, "reaction.resolve", "reaction", reaction_id, format_datetime(resolved_at)
            )
            return self.get_reaction(reaction_id)

    def open_follow_ups(self, *, limit: int = 100) -> tuple[DonorReaction, ...]:
        """Unresolved reactions flagged for follow-up, plus severe ones."""
        open_rows = self._query(
            "SELECT * FROM donor_reactions WHERE resolved_at IS NULL"
            " AND (follow_up_required = 1 OR severity = 'severe')"
            " ORDER BY occurred_at, reaction_id LIMIT ?",
            (validate_page(limit, 0)[0],),
        )
        return tuple(from_row(DonorReaction, row) for row in open_rows)
