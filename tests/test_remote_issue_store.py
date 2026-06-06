"""Remote fridge store: audited writes, latest standing, summary."""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from conftest import ACTOR, audit_values, refused
from remote_issue_helpers import AT, make_issue, make_stock
from veinline.remote_issue_store import RemoteIssueStore
from veinline.store import Store


def _record(store: Store, suffix: str = "1", **stock_overrides: object) -> object:
    fridge = stock_overrides.pop("fridge_id", "FRIDGE-THEATRE")
    return RemoteIssueStore(store).record_issue(
        make_stock(stock_id=f"RS-{suffix}", fridge_id=fridge, **stock_overrides),
        make_issue(issue_id=f"RI-{suffix}", stock_id=f"RS-{suffix}"),
        at=AT, actor=ACTOR)


def test_record_issue_audited_and_round_trips_exact(store: Store) -> None:
    result = _record(store)
    assert result.eligible  # type: ignore[attr-defined]
    assert audit_values(store, "actor") == [ACTOR]
    assert audit_values(store, "action") == ["remote_issue.issue"]
    assert audit_values(store, "entity_type") == ["remote_issue"]
    fetched = RemoteIssueStore(store).get_issue("RI-1")
    assert fetched.stock.current_temperature_celsius == Fraction(4)
    assert fetched.stock.expected_daily_use == Fraction(3, 2)
    assert fetched.par.fill_rate == 1
    assert fetched.replenishment.total_order_units == 2
    refused("remote_issue_not_found",
            lambda: RemoteIssueStore(store).get_issue("RI-9"))


def test_record_issue_refusals_store_nothing(store: Store) -> None:
    _record(store)
    refused("duplicate_remote_stock", lambda: _record(store))
    refused("duplicate_remote_issue", lambda: RemoteIssueStore(store).record_issue(
        make_stock(stock_id="RS-2"), make_issue(issue_id="RI-1", stock_id="RS-2"),
        at=AT, actor=ACTOR))
    refused("remote_stock_mismatch", lambda: RemoteIssueStore(store).record_issue(
        make_stock(stock_id="RS-3"), make_issue(issue_id="RI-3", stock_id="RS-9"),
        at=AT, actor=ACTOR))
    refused("blank_actor", lambda: RemoteIssueStore(store).record_issue(
        make_stock(stock_id="RS-4"), make_issue(issue_id="RI-4", stock_id="RS-4"),
        at=AT, actor=" "))
    assert len(RemoteIssueStore(store).list_issues()) == 1


def test_latest_per_fridge_and_listing(store: Store) -> None:
    _record(store, "1", a_pos_on_hand=3)
    later = AT + timedelta(hours=2)
    RemoteIssueStore(store).record_issue(
        make_stock(stock_id="RS-2"), make_issue(issue_id="RI-2", stock_id="RS-2"),
        at=later, actor=ACTOR)
    _record(store, "3", fridge_id="FRIDGE-ED", o_neg_on_hand=0)
    remote = RemoteIssueStore(store)
    latest = remote.latest_for_fridge("FRIDGE-THEATRE")
    assert latest.stock.stock_id == "RS-2" and not latest.par.below_par
    assert [item.stock.fridge_id for item in remote.latest_per_fridge()] == [
        "FRIDGE-ED", "FRIDGE-THEATRE"]
    assert [item.issue.issue_id for item in remote.list_issues(
        fridge_id="FRIDGE-THEATRE")] == ["RI-1", "RI-2"]
    assert [item.issue.issue_id for item in remote.list_issues(
        patient_ref="PAT-1", limit=2, offset=2)] == ["RI-2"]
    refused("fridge_not_found", lambda: remote.latest_for_fridge("FRIDGE-X"))
    refused("bad_page", lambda: remote.latest_per_fridge(limit=0))


def test_summary_exact_totals_and_alert(store: Store) -> None:
    _record(store, "1")
    _record(store, "2", fridge_id="FRIDGE-ED", o_neg_on_hand=0,
            max_temperature_celsius=Fraction(13, 2), minutes_out_of_band=10,
            longest_excursion_minutes=10, expired_wasted=4)
    # An ineligible issue on the theatre fridge, superseding its stock.
    RemoteIssueStore(store).record_issue(
        make_stock(stock_id="RS-3"),
        make_issue(issue_id="RI-3", stock_id="RS-3", antibody_screen_negative=False),
        at=AT + timedelta(hours=1), actor=ACTOR)
    summary = RemoteIssueStore(store).summary()
    assert summary.alert
    assert summary.below_par_fridges == ("FRIDGE-ED",)
    assert summary.critical_fridges == ("FRIDGE-ED",)
    assert summary.excursion_fridges == ("FRIDGE-ED",)
    assert summary.quarantine_fridges == ()
    assert summary.urgent_fridges == ("FRIDGE-ED",)
    assert summary.total_on_hand == 18 + 14 and summary.total_par == 36
    assert summary.fill_rate == Fraction(8, 9)
    assert summary.total_replenishment_units == 2 + 6
    assert summary.units_received == 200 and summary.units_wasted == 4 + 6
    assert summary.wastage_rate == Fraction(1, 20)
    assert summary.issues_total == 3 and summary.eligible_issues == 2
    assert summary.ineligible_issues == 1
    assert summary.units_requested == 6 and summary.units_allocated == 4


def test_summary_empty(store: Store) -> None:
    summary = RemoteIssueStore(store).summary()
    assert summary.fridges == () and not summary.alert
    assert summary.fill_rate is None and summary.wastage_rate is None
    assert summary.issues_total == 0
