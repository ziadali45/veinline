"""Persistence for donations: collection and lifecycle.

Collection re-evaluates eligibility inside the transaction from the
donor's real donation history; an ineligible donor is refused with
the reason codes, never collected silently, and there is no override
path in this round.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from veinline.blood import BloodGroup
from veinline.donations import (
    DONATION_TYPE_POLICIES,
    Donation,
    DonationKind,
    DonationStatus,
    DonationType,
    IntervalKind,
    ensure_donation_transition,
    require_plausible_haemoglobin,
    require_recordable_volume,
    validate_donation,
)
from veinline.donors import Eligibility, evaluate_eligibility
from veinline.failures import block
from veinline.labels import label_check
from veinline.repository import (
    audit,
    chosen,
    fetch,
    insert,
    mutation,
    page,
    render_values,
    require_new,
    update,
)
from veinline.session_store import donation_count, get_session
from veinline.sessions import SessionStatus
from veinline.store import Store
from veinline.timeutil import stored_datetime, utc_now
from veinline.validation import require_identifier

PLATELET_WINDOW_DAYS = 365


def _types_for_interval(kind: IntervalKind) -> str:
    types = [t.value for t, p in DONATION_TYPE_POLICIES.items() if p.interval_kind is kind]
    return json.dumps(types)


@dataclass(frozen=True)
class HistoryFacts:
    last_whole_blood_on: date | None
    last_platelet_on: date | None
    platelet_donations_last_year: int


def history_facts(store: Store, donor_id: str, on: date) -> HistoryFacts:
    """Interval inputs from real history, as of the assessment date.

    Discarded donations still count: the donor gave the blood whether
    or not the unit was later used. The platelet window is the 365
    days ending on ``on`` inclusive.
    """
    whole_types = _types_for_interval(IntervalKind.WHOLE_BLOOD)
    platelet_types = _types_for_interval(IntervalKind.PLATELET)
    row = store.query_one(
        "SELECT MAX(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
        " THEN substr(collected_at, 1, 10) END) AS last_whole,"
        " MAX(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
        " THEN substr(collected_at, 1, 10) END) AS last_platelet,"
        " SUM(CASE WHEN donation_type IN (SELECT value FROM json_each(?))"
        " AND substr(collected_at, 1, 10) > ? THEN 1 ELSE 0 END) AS platelets_year"
        " FROM donations WHERE donor_id = ? AND substr(collected_at, 1, 10) <= ?",
        (
            whole_types,
            platelet_types,
            platelet_types,
            (on - timedelta(days=PLATELET_WINDOW_DAYS)).isoformat(),
            donor_id,
            on.isoformat(),
        ),
    )
    if row is None:  # aggregate without GROUP BY always yields a row
        return HistoryFacts(None, None, 0)
    return HistoryFacts(
        date.fromisoformat(row["last_whole"]) if row["last_whole"] else None,
        date.fromisoformat(row["last_platelet"]) if row["last_platelet"] else None,
        int(row["platelets_year"] or 0),
    )


def assess_from_history(
    store: Store, donor_id: str, *, on: date, haemoglobin_g_l: int | None, for_platelets: bool
) -> Eligibility:
    donor = store.get_donor(donor_id)
    facts = history_facts(store, donor_id, on)
    return evaluate_eligibility(
        donor,
        on=on,
        haemoglobin_g_l=haemoglobin_g_l,
        last_whole_blood_on=facts.last_whole_blood_on,
        last_platelet_on=facts.last_platelet_on,
        platelet_donations_last_year=facts.platelet_donations_last_year,
        for_platelets=for_platelets,
    )


def _donation_from_row(row: sqlite3.Row) -> Donation:
    return Donation(
        str(row["donation_id"]),
        str(row["donor_id"]),
        DonationType.parse(str(row["donation_type"])),
        BloodGroup.parse(str(row["blood_group"])),
        stored_datetime(str(row["collected_at"])),
        int(row["volume_ml"]),
        int(row["haemoglobin_g_l"]) if row["haemoglobin_g_l"] is not None else None,
        str(row["session_id"]) if row["session_id"] is not None else None,
        DonationStatus.parse(str(row["status"])),
        tuple(json.loads(str(row["eligibility_reason_codes"]))),
        str(row["label_check"]),
        str(row["notes"]),
    )


def get_donation(store: Store, donation_id: str) -> Donation:
    row = fetch(store, "donations", donation_id, "donation_not_found")
    return _donation_from_row(row)


def _check_session_for_collection(store: Store, session_id: str, collected_at: datetime) -> None:
    session = get_session(store, session_id)
    if session.status is not SessionStatus.OPEN:
        block(f"session {session_id} is {session.status.value}, not open", "session_not_open")
    if session.session_date != collected_at.date():
        block(
            f"session {session_id} is dated {session.session_date}, not {collected_at.date()}",
            "session_date_mismatch",
        )
    if donation_count(store, session_id) >= session.capacity:
        block(f"session {session_id} is at capacity {session.capacity}", "session_full")


@mutation
def collect_donation(
    store: Store,
    donation_id: str,
    donor_id: str,
    donation_type: DonationType,
    collected_at: datetime,
    *,
    volume_ml: int,
    haemoglobin_g_l: int,
    actor: str,
    session_id: str | None = None,
    notes: str = "",
    now: datetime | None = None,
) -> Donation:
    require_identifier(donation_id, "donation_id")
    require_recordable_volume(donation_type, volume_ml)
    require_plausible_haemoglobin(haemoglobin_g_l)
    donor = store.get_donor(donor_id)
    candidate = validate_donation(
        Donation(
            donation_id.strip(),
            donor_id,
            donation_type,
            donor.blood_group,
            collected_at,
            volume_ml,
            haemoglobin_g_l,
            session_id,
            label_check=label_check(donation_id.strip()),
            notes=notes.strip(),
        ),
        now=now or utc_now(),
    )
    require_new(store, "donations", candidate.donation_id, "duplicate_donation")
    if session_id is not None:
        _check_session_for_collection(store, session_id, collected_at)
    for_platelets = donation_type.policy.eligibility_kind is DonationKind.PLATELETS
    eligibility = assess_from_history(
        store,
        donor_id,
        on=collected_at.date(),
        haemoglobin_g_l=haemoglobin_g_l,
        for_platelets=for_platelets,
    )
    if not eligibility.eligible:
        block(
            f"donor {donor_id} is not eligible: {', '.join(eligibility.reason_codes)}",
            "donor_ineligible",
        )
    insert(
        store,
        "donations",
        render_values(
            candidate,
            storage=True,
            eligibility_reason_codes=json.dumps(list(eligibility.reason_codes)),
        ),
    )
    detail = f"{candidate.donation_type.value} {candidate.volume_ml}ml {candidate.label}"
    audit(store, actor, "donation.collect", candidate.donation_id, detail)
    return get_donation(store, candidate.donation_id)


def list_donations(
    store: Store,
    donor_id: str | None = None,
    session_id: str | None = None,
    status: DonationStatus | None = None,
    donation_type: DonationType | None = None,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[Donation, ...]:
    candidates: list[tuple[str, object]] = [
        ("donor_id = ?", donor_id),
        ("session_id = ?", session_id),
        ("status = ?", status.value if status else None),
        ("donation_type = ?", donation_type.value if donation_type else None),
        ("substr(collected_at, 1, 10) >= ?", date_from.isoformat() if date_from else None),
        ("substr(collected_at, 1, 10) <= ?", date_to.isoformat() if date_to else None),
    ]
    donation_rows = page(
        store, "donations", chosen(candidates), "collected_at, donation_id", (limit, offset)
    )
    return tuple(map(_donation_from_row, donation_rows))


@mutation
def transition_donation(
    store: Store, donation_id: str, target: DonationStatus, *, actor: str, reason: str = ""
) -> Donation:
    """Quarantine, release, or discard under the transition guard.

    A discard reason is appended to notes as ``discard: <reason>``
    (the schema has no discard-reason column on donations), so the
    original collection notes survive alongside it.
    """
    current = get_donation(store, donation_id)
    cleaned_reason = ensure_donation_transition(current.status, target, reason=reason)
    notes = current.notes
    if target is DonationStatus.DISCARDED:
        entry = f"discard: {cleaned_reason}"
        notes = f"{notes}; {entry}" if notes else entry
    update(store, "donations", donation_id, {"status": target.value, "notes": notes})
    detail = f"{current.status.value}->{target.value}"
    if cleaned_reason:
        detail += f" {cleaned_reason}"
    audit(store, actor, f"donation.{target.value}", donation_id, detail)
    return get_donation(store, donation_id)
