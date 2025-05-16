"""MTP pack issue records and summary through the store."""

from datetime import timedelta
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from test_mtp_store import CRITICAL
from veinline.mtp_store import MtpStore
from veinline.store import Store


def active(store: Store) -> MtpStore:
    mtp_store = MtpStore(store)
    mtp_store.activate(CRITICAL, activation_id="MTP-1", actor=ACTOR, at=NOW)
    return mtp_store


def test_standard_pack_defaults_and_sequential_numbers(store: Store) -> None:
    mtp_store = active(store)
    first = mtp_store.issue_pack("MTP-1", actor=ACTOR, at=NOW + timedelta(minutes=5))
    assert (first.pack_id, first.pack_number) == ("MTP-1-P1", 1)
    assert (first.rbc_transfused, first.plasma_transfused,
            first.platelet_doses_transfused) == (6, 6, 1)
    second = mtp_store.issue_pack("MTP-1", actor=ACTOR, rbc_returned=2, plasma_wasted=1,
                                  at=NOW + timedelta(minutes=20))
    assert second.pack_number == 2
    assert second.rbc_transfused == 4 and second.plasma_transfused == 5
    summary = mtp_store.summary("MTP-1")
    assert summary.totals.plasma_ratio == Fraction(11, 10)
    assert summary.totals.platelet_ratio == Fraction(6, 5)
    assert summary.totals.ratio_compliant is True
    assert summary.totals.wastage_rate == Fraction(1, 26)
    assert summary.totals.return_rate == Fraction(2, 26) == Fraction(1, 13)
    assert summary.next_pack is not None and summary.next_pack.pack_number == 3


def test_pack_refusals(store: Store) -> None:
    mtp_store = active(store)
    refused("mtp_activation_not_found",
            lambda: mtp_store.issue_pack("MTP-404", actor=ACTOR))
    refused("pack_before_activation", lambda: mtp_store.issue_pack(
        "MTP-1", actor=ACTOR, at=NOW - timedelta(minutes=1)))
    refused("pack_accounting_exceeds_issued", lambda: mtp_store.issue_pack(
        "MTP-1", actor=ACTOR, rbc_transfused=6, rbc_returned=1))
    mtp_store.issue_pack("MTP-1", actor=ACTOR, pack_id="PACK-A")
    refused("duplicate_mtp_pack",
            lambda: mtp_store.issue_pack("MTP-1", actor=ACTOR, pack_id="PACK-A"))
    mtp_store.deactivate("MTP-1", actor=ACTOR, bleeding_controlled=True,
                         systolic_bp=115, heart_rate=88, at=NOW + timedelta(hours=1))
    refused("mtp_not_active", lambda: mtp_store.issue_pack("MTP-1", actor=ACTOR))
    summary = mtp_store.summary("MTP-1")
    assert summary.next_pack is None and len(summary.packs) == 1
    actions = [row[0] for row in store.query(
        "SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions == ["mtp_activation.activate", "mtp_pack_issue.issue",
                       "mtp_activation.deactivate"]
