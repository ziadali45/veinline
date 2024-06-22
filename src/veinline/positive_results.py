"""Side effects of a confirmed positive, in the caller's transaction.

An infectious confirmation discards the donation and its issuable
units, permanently defers the donor, and opens lookback cases for
prior donations in the window. An antibody confirmation records the
identified specificity against the donor, deduplicated
case-insensitively so the first recorded spelling stands.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from veinline.blood import BloodGroup
from veinline.donation_rows import DonationSnapshot, discard_donation_units, set_donation_status
from veinline.lookback_store import create_lookback_cases
from veinline.release_rules import PriorDonation, select_lookback_priors
from veinline.store import Store
from veinline.test_algorithm import InterpretationStatus, RecordedResult, interpret_test
from veinline.testing import Result, Stage, TestCode
from veinline.timeutil import format_datetime, stored_datetime


def discard_for_positive(
    store: Store,
    donation: DonationSnapshot,
    code: TestCode,
    by: str,
    at: datetime,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    set_donation_status(store, donation.donation_id, "discarded")
    store.audit(
        by,
        "donation.discarded",
        "donation",
        donation.donation_id,
        f"reactive_test {code.value}",
    )
    units = discard_donation_units(store, donation.donation_id, "reactive_test", by)
    _defer_donor_permanently(store, donation, code, by, at)
    priors = _lookback_priors(store, donation, code)
    cases = create_lookback_cases(
        store,
        donor_id=donation.donor_id,
        trigger_donation_id=donation.donation_id,
        test_code=code,
        priors=priors,
        actor=by,
        created_at=at,
    )
    return units, cases


def _defer_donor_permanently(
    store: Store,
    donation: DonationSnapshot,
    code: TestCode,
    by: str,
    at: datetime,
) -> None:
    reason = f"confirmed positive {code.value}"
    already = store.exists(
        "SELECT 1 FROM donor_deferrals WHERE donor_id = ? AND kind = 'permanent'"
        " AND reason = ? AND lifted_on IS NULL",
        (donation.donor_id, reason),
    )
    if not already:
        store.execute(
            "INSERT INTO donor_deferrals (deferral_id, donor_id, kind,"
            " deferred_until, reason, recorded_on, actor, lifted_on, lifted_by)"
            " VALUES (?, ?, 'permanent', NULL, ?, ?, ?, NULL, '')",
            (
                f"DEF-{uuid4().hex}",
                donation.donor_id,
                reason,
                at.date().isoformat(),
                by,
            ),
        )
        store.audit(by, "donor.permanent_deferral", "donor", donation.donor_id, reason)
    store.update_donor_deferral(
        donation.donor_id,
        deferred_until=None,
        reason=reason,
        permanently_deferred=True,
        actor=by,
    )


def _lookback_priors(
    store: Store, donation: DonationSnapshot, code: TestCode
) -> tuple[PriorDonation, ...]:
    rows = store.query(
        "SELECT donation_id, status, collected_at FROM donations"
        " WHERE donor_id = ? AND donation_id != ? AND collected_at < ?"
        " ORDER BY collected_at, donation_id",
        (donation.donor_id, donation.donation_id, format_datetime(donation.collected_at)),
    )
    histories = _marker_histories(store, donation, code)
    priors: list[PriorDonation] = []
    last_negative: datetime | None = None
    for row in rows:
        collected = stored_datetime(str(row["collected_at"]))
        history = tuple(histories.get(str(row["donation_id"]), ()))
        marker = interpret_test(code, history).status if history else None
        if marker is InterpretationStatus.CONFIRMED_NEGATIVE:
            last_negative = collected
        priors.append(PriorDonation(str(row["donation_id"]), collected, str(row["status"]), marker))
    return select_lookback_priors(
        priors, trigger_collected_at=donation.collected_at, last_confirmed_negative_at=last_negative
    )


def _marker_histories(
    store: Store, donation: DonationSnapshot, code: TestCode
) -> dict[str, list[RecordedResult]]:
    rows = store.query(
        "SELECT r.donation_id, r.stage, r.result, r.confirmed_group, r.detail"
        " FROM test_results r JOIN donations d ON d.donation_id = r.donation_id"
        " WHERE d.donor_id = ? AND r.test_code = ? AND d.donation_id != ?"
        " ORDER BY r.rowid",
        (donation.donor_id, code.value, donation.donation_id),
    )
    histories: dict[str, list[RecordedResult]] = {}
    for row in rows:
        group = row["confirmed_group"]
        entry = RecordedResult(
            Stage.parse(str(row["stage"])),
            Result.parse(str(row["result"])),
            BloodGroup.parse(str(group)) if group is not None else None,
            str(row["detail"]),
        )
        histories.setdefault(str(row["donation_id"]), []).append(entry)
    return histories


def record_antibody(
    store: Store, donation: DonationSnapshot, specificity: str, by: str, at: datetime
) -> bool:
    exists = store.exists(
        "SELECT 1 FROM donor_antibodies WHERE donor_id = ? AND lower(specificity) = lower(?)",
        (donation.donor_id, specificity),
    )
    if exists:
        return False
    store.execute(
        "INSERT INTO donor_antibodies (donor_id, specificity, identified_on, notes)"
        " VALUES (?, ?, ?, ?)",
        (
            donation.donor_id,
            specificity,
            at.date().isoformat(),
            f"identified on donation {donation.donation_id}",
        ),
    )
    store.audit(by, "donor.antibody_identified", "donor", donation.donor_id, specificity)
    return True
