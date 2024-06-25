"""Lookback cases: creation on a confirmed positive, worklist, closure.

A case links a triggering confirmed-positive donation to one earlier
donation from the same donor. Status moves ``open`` to ``cleared`` or
``confirmed``, and from either of those to ``closed``; an open case
can never be closed without an outcome. Priority is derived from the
prior donation's status (released priors first), never stored, so it
cannot go stale when a prior donation changes state.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from veinline.donation_rows import discard_donation_units
from veinline.errors import ConflictError, NotFoundError, ValidationError
from veinline.release_rules import PriorDonation
from veinline.store import Store, require_actor
from veinline.testing import TestCode
from veinline.timeutil import format_datetime, stored_datetime, utc_now
from veinline.validation import validate_page

LOOKBACK_STATUSES: tuple[str, ...] = ("open", "cleared", "confirmed", "closed")
LOOKBACK_OUTCOMES: tuple[str, ...] = ("cleared", "confirmed", "closed")


@dataclass(frozen=True)
class LookbackCase:
    case_id: str
    donor_id: str
    trigger_donation_id: str
    prior_donation_id: str
    test_code: TestCode
    status: str
    priority: str
    prior_donation_status: str
    prior_collected_at: datetime
    created_at: datetime
    resolved_at: datetime | None
    resolution_notes: str


@dataclass(frozen=True)
class LookbackResolution:
    case: LookbackCase
    units_discarded: tuple[str, ...]


def create_lookback_cases(
    store: Store,
    *,
    donor_id: str,
    trigger_donation_id: str,
    test_code: TestCode,
    priors: tuple[PriorDonation, ...],
    actor: str,
    created_at: datetime,
) -> tuple[str, ...]:
    """Insert one open case per prior, skipping existing open cases.

    Dedupe is on (prior donation, test) among open cases only: a
    cleared case from an earlier trigger does not suppress a new case
    when the donor confirms positive again.
    """
    created: list[str] = []
    for prior in priors:
        duplicate = store.exists(
            "SELECT 1 FROM lookback_cases WHERE prior_donation_id = ?"
            " AND test_code = ? AND status = 'open'",
            (prior.donation_id, test_code.value),
        )
        if duplicate:
            continue
        case_id = f"LB-{uuid4().hex}"
        store.execute(
            "INSERT INTO lookback_cases (case_id, donor_id, trigger_donation_id,"
            " prior_donation_id, test_code, status, created_at, resolved_at,"
            " resolution_notes) VALUES (?, ?, ?, ?, ?, 'open', ?, NULL, '')",
            (
                case_id,
                donor_id,
                trigger_donation_id,
                prior.donation_id,
                test_code.value,
                format_datetime(created_at),
            ),
        )
        detail = f"{test_code.value} prior={prior.donation_id} trigger={trigger_donation_id}"
        store.audit(actor, "lookback.created", "lookback_case", case_id, detail)
        created.append(case_id)
    return tuple(created)


def _case_from_row(row: sqlite3.Row) -> LookbackCase:
    prior_status = str(row["prior_status"])
    resolved = row["resolved_at"]
    return LookbackCase(
        str(row["case_id"]),
        str(row["donor_id"]),
        str(row["trigger_donation_id"]),
        str(row["prior_donation_id"]),
        TestCode.parse(str(row["test_code"])),
        str(row["status"]),
        "high" if prior_status == "released" else "standard",
        prior_status,
        stored_datetime(str(row["prior_collected_at"])),
        stored_datetime(str(row["created_at"])),
        stored_datetime(str(resolved)) if resolved is not None else None,
        str(row["resolution_notes"]),
    )


_CASE_SELECT = (
    "SELECT c.*, d.status AS prior_status, d.collected_at AS prior_collected_at"
    " FROM lookback_cases c JOIN donations d ON d.donation_id = c.prior_donation_id"
)


class LookbackStore:
    """Repository for lookback cases over a shared ``Store``."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def get_case(self, case_id: str) -> LookbackCase:
        row = self._store.query_one(_CASE_SELECT + " WHERE c.case_id = ?", (case_id,))
        if row is None:
            raise NotFoundError(f"lookback case {case_id} not found", code="lookback_not_found")
        return _case_from_row(row)

    def list_cases(
        self,
        *,
        status: str | None = None,
        donor_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[LookbackCase, ...]:
        if status is not None and status not in LOOKBACK_STATUSES:
            valid = ", ".join(LOOKBACK_STATUSES)
            message = f"unknown lookback status {status!r}; expected one of {valid}"
            raise ValidationError(message, code="unknown_lookback_status")
        validate_page(limit, offset)
        rows = self._store.query(
            _CASE_SELECT + " WHERE (? IS NULL OR c.status = ?) AND (? IS NULL OR c.donor_id = ?)"
            " ORDER BY CASE WHEN d.status = 'released' THEN 0 ELSE 1 END,"
            " d.collected_at, c.case_id LIMIT ? OFFSET ?",
            (status, status, donor_id, donor_id, limit, offset),
        )
        return tuple(_case_from_row(row) for row in rows)

    def resolve_case(
        self,
        case_id: str,
        *,
        outcome: str,
        actor: str,
        notes: str,
        resolved_at: datetime | None = None,
    ) -> LookbackResolution:
        """Move a case to cleared/confirmed, or close a decided case.

        ``confirmed`` discards the prior donation's remaining
        quarantined/available units (reason ``lookback_confirmed``)
        and marks the prior donation discarded; pooled, split,
        expired, and already discarded units are untouched because
        they are no longer issuable stock of that donation. Closing
        appends to the resolution notes and keeps the original
        resolution time.
        """
        actor = require_actor(actor)
        if outcome not in LOOKBACK_OUTCOMES:
            valid = ", ".join(LOOKBACK_OUTCOMES)
            message = f"unknown lookback outcome {outcome!r}; expected one of {valid}"
            raise ValidationError(message, code="unknown_lookback_outcome")
        if not notes.strip():
            raise ValidationError(
                "lookback resolution requires notes", code="blank_resolution_notes"
            )
        moment = resolved_at or utc_now()
        with self._store.transaction():
            case = self.get_case(case_id)
            self._check_transition(case, outcome)
            units = self._discard_prior_units(case, actor) if outcome == "confirmed" else ()
            combined_notes = (
                f"{case.resolution_notes}; {notes.strip()}"
                if outcome == "closed" and case.resolution_notes
                else notes.strip()
            )
            self._store.execute(
                "UPDATE lookback_cases SET status = ?, resolved_at = ?,"
                " resolution_notes = ? WHERE case_id = ?",
                (outcome, format_datetime(case.resolved_at or moment), combined_notes, case_id),
            )
            self._store.audit(
                actor, f"lookback.{outcome}", "lookback_case", case_id, combined_notes
            )
            return LookbackResolution(case=self.get_case(case_id), units_discarded=units)

    @staticmethod
    def _check_transition(case: LookbackCase, outcome: str) -> None:
        allowed = {
            "open": ("cleared", "confirmed"),
            "cleared": ("closed",),
            "confirmed": ("closed",),
            "closed": (),
        }[case.status]
        if outcome not in allowed:
            message = f"lookback case {case.case_id} is {case.status}, cannot become {outcome}"
            raise ConflictError(message, code="invalid_lookback_transition")

    def _discard_prior_units(self, case: LookbackCase, actor: str) -> tuple[str, ...]:
        unit_ids = discard_donation_units(
            self._store, case.prior_donation_id, "lookback_confirmed", actor
        )
        if case.prior_donation_status != "discarded":
            self._store.execute(
                "UPDATE donations SET status = 'discarded' WHERE donation_id = ?",
                (case.prior_donation_id,),
            )
            detail = f"lookback_confirmed case={case.case_id}"
            self._store.audit(
                actor, "donation.discarded", "donation", case.prior_donation_id, detail
            )
        return unit_ids
