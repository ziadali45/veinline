"""Persistence for donor adverse-event surveillance.

The store owns the snapshots rates depend on: when an event links a
donation, its site comes from that donation's collection session and
its first-time/repeat flag from the donor's donation history at that
donation, and a report claiming otherwise is refused rather than
stored. Unlinked events (a reaction at an attempted donation that
never became a donation row) carry the site and experience the
reporter states. Denominators for the summary are counted from
donations in the same period with the same classification, so
numerator and denominator can never drift apart in definition.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from veinline import donor_safety as ds
from veinline.donation_store import DonationStore
from veinline.donations import DonationType
from veinline.failures import block
from veinline.repository import Repository
from veinline.session_store import SessionStore
from veinline.store import Store
from veinline.timeutil import format_datetime, utc_now
from veinline.validation import validate_page

_APHERESIS_TYPES = frozenset({DonationType.PLATELET_APHERESIS,
                              DonationType.PLASMA_APHERESIS})
# An event may precede the collection timestamp (syncope at needle
# insertion, before the bag is labelled) by a day, and a delayed
# nerve injury may present weeks later; outside that window the link
# to this donation is not credible and is refused.
_EARLIEST_BEFORE_COLLECTION = timedelta(days=1)
_LATEST_AFTER_COLLECTION = timedelta(days=45)


class DonorSafetyStore(Repository):
    """Donor safety events and follow-ups over a shared store."""

    def __init__(self, store: Store) -> None:
        super().__init__(store)
        self._donations = DonationStore(store)
        self._sessions = SessionStore(store)

    def get_event(self, event_id: str) -> ds.DonorSafetyEvent:
        return self._get("donor_safety_events", event_id, "donor_safety_event_not_found",
                         ds.DonorSafetyEvent)

    def list_events(self, *, donor_id: str | None = None,
                    event_type: ds.DonorEventType | None = None,
                    site_name: str | None = None, limit: int = 100,
                    offset: int = 0) -> tuple[ds.DonorSafetyEvent, ...]:
        filters: dict[str, object] = {"donor_id": donor_id, "event_type": event_type,
                   "site_name": site_name}
        return self._page("donor_safety_events", filters, "occurred_at, event_id",
                          ds.DonorSafetyEvent, limit=limit, offset=offset)

    def _experience_at(self, donor_id: str, collected_at: datetime,
                       donation_id: str) -> ds.DonorExperience:
        """First-time when no earlier donation by this donor exists."""
        prior = self._count(
            "SELECT COUNT(*) FROM donations WHERE donor_id = ?"
            " AND (collected_at < ? OR (collected_at = ? AND donation_id < ?))",
            (donor_id, format_datetime(collected_at), format_datetime(collected_at),
             donation_id))
        return ds.DonorExperience.FIRST_TIME if prior == 0 else ds.DonorExperience.REPEAT

    def _snapshot(self, event: ds.DonorSafetyEvent) -> ds.DonorSafetyEvent:
        """Fill or verify site/experience from the linked donation."""
        if event.donation_id is None:
            return event
        donation = self._donations.get_donation(event.donation_id.strip())
        if donation.donor_id != event.donor_id.strip():
            block(f"donation {donation.donation_id} belongs to {donation.donor_id}",
                  "donor_safety_donation_mismatch")
        if not donation.collected_at - _EARLIEST_BEFORE_COLLECTION <= event.occurred_at \
                <= donation.collected_at + _LATEST_AFTER_COLLECTION:
            block(f"event at {event.occurred_at.isoformat()} is outside the window"
                  f" around donation {donation.donation_id} collected"
                  f" {donation.collected_at.isoformat()}",
                  "donor_safety_event_outside_donation_window")
        if event.event_type is ds.DonorEventType.CITRATE_TOXICITY \
                and donation.donation_type not in _APHERESIS_TYPES:
            block("citrate toxicity arises from apheresis return, not"
                  f" {donation.donation_type.value}", "citrate_requires_apheresis")
        site_name = event.site_name.strip()
        if donation.session_id is not None:
            session_site = self._sessions.get_session(donation.session_id).site_name
            if site_name and site_name != session_site:
                block(f"site {site_name} does not match session site {session_site}",
                      "donor_safety_site_mismatch")
            site_name = session_site
        experience = self._experience_at(donation.donor_id, donation.collected_at,
                                         donation.donation_id)
        return replace(event, site_name=site_name, experience=experience)

    def record_event(self, event: ds.DonorSafetyEvent, *, actor: str,
                     now: datetime | None = None) -> ds.DonorSafetyEvent:
        """Record one graded event; severity/imputability pre-derived.

        The caller derives grade and imputability with
        ``assess_event`` and the chase date with ``follow_up_due_at``;
        validation re-derives all three, so what is stored is exactly
        what the evidence earns.
        """
        with self._write(actor) as recorder:
            self._store.get_donor(event.donor_id.strip())
            snapshotted = self._snapshot(replace(event, actor=recorder))
            checked = ds.validate_event(snapshotted, now=now or utc_now())
            self._require_new("donor_safety_events", checked.event_id,
                              "duplicate_donor_safety_event")
            self._insert("donor_safety_events", checked)
            detail = (f"{checked.event_type.value} {checked.severity.value}"
                      f" {checked.imputability.value} at {checked.site_name}"
                      f" ({checked.experience.value})")
            self._audit_event(recorder, "donor_safety.report", checked.event_id, detail)
            return self.get_event(checked.event_id)

    def list_follow_ups(self, event_id: str, *, limit: int = 100,
                        offset: int = 0) -> tuple[ds.DonorSafetyFollowUp, ...]:
        return self._page("donor_safety_followups", {"event_id": event_id},
                          "attempted_at, followup_id", ds.DonorSafetyFollowUp,
                          limit=limit, offset=offset)

    def state_for(self, event: ds.DonorSafetyEvent, *,
                  now: datetime) -> ds.FollowUpState:
        attempts = self.list_follow_ups(event.event_id, limit=1000)
        return ds.follow_up_state(event, attempts, now=now)

    def record_follow_up(self, follow_up: ds.DonorSafetyFollowUp, *, actor: str,
                         now: datetime | None = None,
                         ) -> tuple[ds.DonorSafetyFollowUp, ds.FollowUpState]:
        """Record one chase attempt; a completed chase stays completed."""
        moment = now or utc_now()
        with self._write(actor) as recorder:
            event = self.get_event(follow_up.event_id.strip())
            checked = ds.validate_follow_up(replace(follow_up, actor=recorder),
                                            event=event, now=moment)
            state = self.state_for(event, now=moment)
            if state.completed:
                block(f"event {event.event_id} follow-up already completed"
                      f" at {state.completed_at}", "follow_up_already_completed")
            self._require_new("donor_safety_followups", checked.followup_id,
                              "duplicate_donor_safety_followup")
            self._insert("donor_safety_followups", checked)
            detail = f"{checked.method.value} {checked.outcome.value}"
            self._audit_event(recorder, "donor_safety.followup", checked.event_id,
                              f"{checked.followup_id}: {detail}")
            stored = self._get("donor_safety_followups", checked.followup_id,
                               "donor_safety_followup_not_found", ds.DonorSafetyFollowUp)
            return stored, self.state_for(event, now=moment)

    def overdue_events(self, *, now: datetime,
                       limit: int = 100) -> tuple[tuple[ds.DonorSafetyEvent,
                                                         ds.FollowUpState], ...]:
        """Open events whose chase date has passed, oldest due first."""
        validate_page(limit, 0)
        candidates = self._query_records(
            ds.DonorSafetyEvent,
            "SELECT * FROM donor_safety_events WHERE follow_up_due_at < ?"
            " ORDER BY follow_up_due_at, event_id",
            (format_datetime(now),))
        overdue = []
        for event in candidates:
            state = self.state_for(event, now=now)
            if state.overdue:
                overdue.append((event, state))
        overdue.sort(key=lambda pair: (pair[1].due_at, pair[0].event_id))
        return tuple(overdue[:limit])
