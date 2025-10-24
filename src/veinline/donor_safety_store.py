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

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction

from veinline import donor_safety as ds
from veinline.donation_store import DonationStore
from veinline.donations import DonationType
from veinline.failures import block, reject
from veinline.records import from_rows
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



@dataclass(frozen=True)
class DonorSafetySummary:
    """One period's surveillance return, exact rates throughout."""

    start: datetime
    end: datetime
    as_of: datetime
    donations: int
    total_events: int
    severe_events: int
    unlinked_events: int
    overall_rate: Fraction | None
    by_type: tuple[ds.RateCell, ...]
    by_site: tuple[ds.RateCell, ...]
    by_experience: tuple[ds.RateCell, ...]
    risk_factors: tuple[ds.RiskFactorCell, ...]
    completion: ds.FollowUpCompletion
    overdue_event_ids: tuple[str, ...]
    severe_event_ids: tuple[str, ...]
    alert_types: tuple[str, ...]
    trend: ds.TrendAssessment
    comparison: ds.PeriodComparison

    @property
    def needs_action(self) -> bool:
        """Severe events or an overdue chase: the exit-1 condition."""
        return bool(self.severe_event_ids or self.overdue_event_ids)


def _month_bounds(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """Calendar-month slices intersecting ``[start, end)``, labelled."""
    bounds = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        following = (cursor + timedelta(days=32)).replace(day=1)
        bounds.append((cursor.strftime("%Y-%m"), max(cursor, start), min(following, end)))
        cursor = following
    return bounds


class _SummaryQueries:
    """Period counting shared by the summary; see ``DonorSafetyStore``."""

    _store: Store

    def _denominators(self, start: datetime, end: datetime,
                      ) -> tuple[int, dict[str, int], dict[str, int]]:
        """Donations in period, split by session site and experience.

        Experience uses the same prior-donation test as the event
        snapshot; a donation with no session counts under
        ``unassigned`` rather than vanishing from the denominator.
        """
        rows = self._store.query(
            "SELECT COALESCE(s.site_name, 'unassigned') AS site,"
            " CASE WHEN EXISTS (SELECT 1 FROM donations prior"
            "  WHERE prior.donor_id = d.donor_id"
            "  AND (prior.collected_at < d.collected_at"
            "   OR (prior.collected_at = d.collected_at"
            "    AND prior.donation_id < d.donation_id)))"
            " THEN 'repeat' ELSE 'first_time' END AS experience,"
            " COUNT(*) AS n FROM donations d"
            " LEFT JOIN collection_sessions s ON s.session_id = d.session_id"
            " WHERE d.collected_at >= ? AND d.collected_at < ?"
            " GROUP BY site, experience",
            (format_datetime(start), format_datetime(end)))
        by_site: dict[str, int] = {}
        by_experience: dict[str, int] = {}
        for row in rows:
            by_site[str(row["site"])] = by_site.get(str(row["site"]), 0) + int(row["n"])
            key = str(row["experience"])
            by_experience[key] = by_experience.get(key, 0) + int(row["n"])
        return sum(by_site.values()), by_site, by_experience

    def _events_between(self, start: datetime,
                        end: datetime) -> tuple[ds.DonorSafetyEvent, ...]:
        rows = self._store.query(
            "SELECT * FROM donor_safety_events"
            " WHERE occurred_at >= ? AND occurred_at < ?"
            " ORDER BY occurred_at, event_id",
            (format_datetime(start), format_datetime(end)))
        return from_rows(ds.DonorSafetyEvent, rows)

    def _period_counts(self, start: datetime, end: datetime) -> tuple[int, int]:
        donations, _, _ = self._denominators(start, end)
        return len(self._events_between(start, end)), donations



class DonorSafetyStore(Repository, _SummaryQueries):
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

    def summary(self, start: datetime, end: datetime, *,
                now: datetime | None = None) -> DonorSafetySummary:
        """The period return: exact rates, chase state, trend, signal.

        Events count by occurrence in ``[start, end)``; donations by
        collection in the same window. The trend fits calendar-month
        rates inside the window and the comparison sets the window
        against the equal-length window before it.
        """
        moment = now or utc_now()
        if end <= start:
            reject("summary end must be after its start", "summary_period_empty")
        donations, site_denominators, experience_denominators = \
            self._denominators(start, end)
        events = self._events_between(start, end)
        by_type = ds.rates_by_type(events, donations)
        pairs = tuple((event, self.state_for(event, now=moment)) for event in events)
        monthly = tuple(
            ds.period_rate(label, *self._period_counts(month_start, month_end))
            for label, month_start, month_end in _month_bounds(start, end))
        span = end - start
        prior_events, prior_donations = self._period_counts(start - span, start)
        comparison = ds.compare_periods(
            ds.period_rate("current", len(events), donations),
            ds.period_rate("prior", prior_events, prior_donations))
        severe_ids = tuple(event.event_id for event in events if event.is_severe)
        return DonorSafetySummary(
            start=start, end=end, as_of=moment, donations=donations,
            total_events=len(events), severe_events=len(severe_ids),
            unlinked_events=sum(1 for e in events if e.donation_id is None),
            overall_rate=ds.rate_per_10000(len(events), donations), by_type=by_type,
            by_site=ds.rates_by_site(events, site_denominators),
            by_experience=ds.rates_by_experience(events, experience_denominators),
            risk_factors=ds.risk_factor_cells(events),
            completion=ds.follow_up_completion(pairs, now=moment),
            overdue_event_ids=tuple(e.event_id for e, state in pairs if state.overdue),
            severe_event_ids=severe_ids, alert_types=ds.alert_types(by_type),
            trend=ds.assess_trend(monthly), comparison=comparison)
