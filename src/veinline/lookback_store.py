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
from veinline.errors import NotFoundError
from veinline.failures import block, reject
from veinline.records import from_row
from veinline.release_rules import PriorDonation
from veinline.repository import Repository
from veinline.store import Store
from veinline.testing import TestCode
from veinline.timeutil import format_datetime, utc_now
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


def create_lookback_cases(store: Store, *, donor_id: str, trigger_donation_id: str,
                          test_code: TestCode, priors: tuple[PriorDonation, ...], actor: str,
                          created_at: datetime) -> tuple[str, ...]:
    """Insert one open case per prior, skipping existing open cases.

    Dedupe is on (prior donation, test) among open cases only: a
    cleared case from an earlier trigger does not suppress a new case
    when the donor confirms positive again.
    """
    created: list[str] = []
    for prior in priors:
        if store.exists("SELECT 1 FROM lookback_cases WHERE prior_donation_id = ?"
                        " AND test_code = ? AND status = 'open'",
                        (prior.donation_id, test_code.value)):
            continue
        case_id = f"LB-{uuid4().hex}"
        store.execute(
            "INSERT INTO lookback_cases (case_id, donor_id, trigger_donation_id,"
            " prior_donation_id, test_code, status, created_at, resolved_at,"
            " resolution_notes) VALUES (?, ?, ?, ?, ?, 'open', ?, NULL, '')",
            (case_id, donor_id, trigger_donation_id, prior.donation_id, test_code.value,
             format_datetime(created_at)))
        detail = f"{test_code.value} prior={prior.donation_id} trigger={trigger_donation_id}"
        store.audit(actor, "lookback.created", "lookback_case", case_id, detail)
        created.append(case_id)
    return tuple(created)


_CASE_SELECT = (
    "SELECT c.*, d.status AS prior_status, d.collected_at AS prior_collected_at"
    " FROM lookback_cases c JOIN donations d ON d.donation_id = c.prior_donation_id"
)


def _case(case_row: sqlite3.Row) -> LookbackCase:
    prior_status = str(case_row["prior_status"])
    return from_row(LookbackCase, case_row,
                    priority="high" if prior_status == "released" else "standard",
                    prior_donation_status=prior_status)


class LookbackStore(Repository):
    """Repository for lookback cases over a shared ``Store``."""

    def get_case(self, case_id: str) -> LookbackCase:
        case_row = self._query_one(_CASE_SELECT + " WHERE c.case_id = ?", (case_id,))
        if case_row is None:
            raise NotFoundError(f"lookback case {case_id} not found", code="lookback_not_found")
        return _case(case_row)

    def list_cases(self, *, status: str | None = None, donor_id: str | None = None,
                   limit: int = 100, offset: int = 0) -> tuple[LookbackCase, ...]:
        if status is not None and status not in LOOKBACK_STATUSES:
            reject(f"unknown lookback status {status!r}; expected one of "
                   f"{', '.join(LOOKBACK_STATUSES)}", "unknown_lookback_status")
        validate_page(limit, offset)
        case_rows = self._query(
            _CASE_SELECT + " WHERE (? IS NULL OR c.status = ?) AND (? IS NULL OR c.donor_id = ?)"
            " ORDER BY CASE WHEN d.status = 'released' THEN 0 ELSE 1 END,"
            " d.collected_at, c.case_id LIMIT ? OFFSET ?",
            (status, status, donor_id, donor_id, limit, offset))
        return tuple(_case(case_row) for case_row in case_rows)

    def resolve_case(self, case_id: str, *, outcome: str, actor: str, notes: str,
                     resolved_at: datetime | None = None) -> LookbackResolution:
        """Move a case to cleared/confirmed, or close a decided case.

        ``confirmed`` discards the prior donation's remaining
        quarantined/available units (reason ``lookback_confirmed``)
        and marks the prior donation discarded; pooled, split,
        expired, and already discarded units are untouched because
        they are no longer issuable stock of that donation. Closing
        appends to the resolution notes and keeps the original
        resolution time.
        """
        if outcome not in LOOKBACK_OUTCOMES:
            reject(f"unknown lookback outcome {outcome!r}; expected one of "
                   f"{', '.join(LOOKBACK_OUTCOMES)}", "unknown_lookback_outcome")
        if not notes.strip():
            reject("lookback resolution requires notes", "blank_resolution_notes")
        resolution_instant = resolved_at or utc_now()
        with self._write(actor) as resolver:
            case = self.get_case(case_id)
            self._check_transition(case, outcome)
            units = self._discard_prior_units(case, resolver) if outcome == "confirmed" else ()
            combined_notes = (f"{case.resolution_notes}; {notes.strip()}"
                              if outcome == "closed" and case.resolution_notes else notes.strip())
            self._execute(
                "UPDATE lookback_cases SET status = ?, resolved_at = ?,"
                " resolution_notes = ? WHERE case_id = ?",
                (outcome, format_datetime(case.resolved_at or resolution_instant),
                 combined_notes, case_id))
            self._audit(actor, f"lookback.{outcome}", "lookback_case", case_id, combined_notes)
            return LookbackResolution(case=self.get_case(case_id), units_discarded=units)

    @staticmethod
    def _check_transition(case: LookbackCase, outcome: str) -> None:
        allowed = {"open": ("cleared", "confirmed"), "cleared": ("closed",),
                   "confirmed": ("closed",), "closed": ()}[case.status]
        if outcome not in allowed:
            block(f"lookback case {case.case_id} is {case.status}, cannot become {outcome}",
                  "invalid_lookback_transition")

    def _discard_prior_units(self, case: LookbackCase, actor: str) -> tuple[str, ...]:
        unit_ids = discard_donation_units(self._store, case.prior_donation_id,
                                          "lookback_confirmed", actor)
        if case.prior_donation_status != "discarded":
            self._execute("UPDATE donations SET status = 'discarded' WHERE donation_id = ?",
                          (case.prior_donation_id,))
            self._audit(actor, "donation.discarded", "donation", case.prior_donation_id,
                        f"lookback_confirmed case={case.case_id}")
        return unit_ids
