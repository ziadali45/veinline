"""Reaction repository: recording, resolution, follow-up chase list."""

from __future__ import annotations

from datetime import datetime, timedelta

from conftest import ACTOR, NOW, make_donor, refused
from donation_helpers import COLLECTED_AT, collect, make_reaction, react
from veinline.reaction_store import ReactionStore
from veinline.reactions import DonorReaction, ReactionSeverity, ReactionType
from veinline.store import Store


def listed_ids(store: Store, **filters: object) -> list[str]:
    reactions = ReactionStore(store).list_reactions(**filters)  # type: ignore[arg-type]
    return [item.reaction_id for item in reactions]


def resolve(
    store: Store, reaction_id: str, at: datetime, actor: str = ACTOR, notes: str = ""
) -> DonorReaction:
    return ReactionStore(store).resolve_reaction(
        reaction_id, resolved_at=at, actor=actor, follow_up_notes=notes
    )


def test_record_and_list_reaction(store_with_donor: Store) -> None:
    collect(store_with_donor)
    recorded = react(store_with_donor, make_reaction(donation_id="DON-1"))
    assert recorded.reaction_type is ReactionType.VASOVAGAL
    assert recorded.donation_id == "DON-1"
    assert recorded.symptoms == "felt faint"
    assert not recorded.is_resolved
    assert listed_ids(store_with_donor, donor_id="D-1") == ["R-1"]
    assert listed_ids(store_with_donor, donation_id="DON-1") == ["R-1"]
    assert ReactionStore(store_with_donor).list_reactions(donor_id="D-404") == ()
    trail = store_with_donor.audit_trail("reaction", "R-1")
    assert [(row["action"], row["detail"]) for row in trail] == [
        ("reaction.record", "vasovagal mild")
    ]


def test_record_reaction_refuses_mismatch_and_duplicate(store_with_donor: Store) -> None:
    collect(store_with_donor)
    store_with_donor.add_donor(make_donor("D-2"), actor=ACTOR, today=NOW.date())
    refused(
        "reaction_donation_mismatch",
        lambda: react(store_with_donor, make_reaction(donor_id="D-2", donation_id="DON-1")),
    )
    refused(
        "donation_not_found", lambda: react(store_with_donor, make_reaction(donation_id="DON-404"))
    )
    refused("donor_not_found", lambda: react(store_with_donor, make_reaction(donor_id="D-404")))
    react(store_with_donor, make_reaction())
    refused("duplicate_reaction", lambda: react(store_with_donor, make_reaction()))
    assert len(ReactionStore(store_with_donor).list_reactions()) == 1


def test_resolve_reaction_appends_follow_up_notes(store_with_donor: Store) -> None:
    moderate = make_reaction(severity=ReactionSeverity.MODERATE, follow_up_required=True)
    react(store_with_donor, moderate)
    resolved_at = COLLECTED_AT + timedelta(hours=5)
    resolved = resolve(
        store_with_donor, "R-1", resolved_at, actor="nurse-2", notes="donor contacted, feeling well"
    )
    assert resolved.resolved_at == resolved_at
    assert resolved.follow_up_notes == "donor contacted, feeling well"
    assert not resolved.needs_follow_up
    actions = [row["action"] for row in store_with_donor.audit_trail("reaction", "R-1")]
    assert actions == ["reaction.record", "reaction.resolve"]
    refused("reaction_already_resolved", lambda: resolve(store_with_donor, "R-1", resolved_at))


def test_resolve_reaction_validation(store_with_donor: Store) -> None:
    react(store_with_donor, make_reaction())
    refused(
        "resolved_before_occurred",
        lambda: resolve(store_with_donor, "R-1", COLLECTED_AT - timedelta(minutes=1)),
    )
    refused("reaction_not_found", lambda: resolve(store_with_donor, "R-404", NOW))
    refused("reaction_not_found", lambda: ReactionStore(store_with_donor).get_reaction("R-404"))
    assert ReactionStore(store_with_donor).get_reaction("R-1").resolved_at is None


def test_open_follow_ups_includes_flagged_and_severe(store_with_donor: Store) -> None:
    react(store_with_donor, make_reaction("R-MILD"))
    react(
        store_with_donor,
        make_reaction("R-FLAG", severity=ReactionSeverity.MODERATE, follow_up_required=True),
    )
    react(
        store_with_donor,
        make_reaction(
            "R-SEVERE",
            reaction_type=ReactionType.NERVE_INJURY,
            severity=ReactionSeverity.SEVERE,
            follow_up_required=True,
            symptoms="shooting pain",
        ),
    )
    pending = ReactionStore(store_with_donor).open_follow_ups()
    assert [item.reaction_id for item in pending] == ["R-FLAG", "R-SEVERE"]
    resolve(store_with_donor, "R-FLAG", NOW, notes="recovered")
    remaining = ReactionStore(store_with_donor).open_follow_ups()
    assert [item.reaction_id for item in remaining] == ["R-SEVERE"]
    assert remaining[0].is_follow_up_due(NOW)
    assert ReactionStore(store_with_donor).open_follow_ups(limit=1)[0].reaction_id == "R-SEVERE"
    refused("bad_page", lambda: ReactionStore(store_with_donor).open_follow_ups(limit=0))
