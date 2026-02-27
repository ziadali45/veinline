"""Store: enrolment guards, audit, live coverage and summary."""

from datetime import date
from fractions import Fraction

from conftest import ACTOR, TODAY, make_donor, refused
from donor_panel_helpers import donate, enrol_typed, type_donor
from veinline import donor_panel as panel
from veinline.donor_panel_store import DonorPanelStore
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.store import Store


def test_enrol_round_trip_audit_and_listing(store: Store) -> None:
    type_donor(store, "D-1", ("K", "Fya", "Fyb"))
    record = DonorPanelStore(store).enrol("D-1", date(2026, 12, 21),
                                          actor=ACTOR, notes="drive")
    assert record.typed_count_at_enrolment == 16
    assert record.negative_count_at_enrolment == 3 and record.actor == ACTOR
    assert DonorPanelStore(store).get_membership("D-1") == record
    assert [m.donor_id for m in DonorPanelStore(store).list_members()] == ["D-1"]
    actions = [str(row["action"]) for row in
               store.audit_trail("donor_panel", "D-1")]
    assert actions == ["donor_panel.enrolled"]
    refused("duplicate_panel_member", lambda: DonorPanelStore(store).enrol(
        "D-1", date(2026, 12, 22), actor=ACTOR))


def test_enrol_refusals(store: Store) -> None:
    refused("donor_not_found", lambda: DonorPanelStore(store).enrol(
        "D-404", TODAY, actor=ACTOR))
    store.add_donor(make_donor("D-2"), actor=ACTOR, today=TODAY)
    refused("phenotype_not_found", lambda: DonorPanelStore(store).enrol(
        "D-2", TODAY, actor=ACTOR))
    type_donor(store, "D-3", ("K",), typed=ANTIGEN_ORDER[:4])
    refused("panel_donor_under_typed", lambda: DonorPanelStore(store).enrol(
        "D-3", TODAY, actor=ACTOR))
    type_donor(store, "D-4", ANTIGEN_ORDER)
    store.update_donor_deferral("D-4", deferred_until=None,
                                reason="permanent", permanently_deferred=True,
                                actor=ACTOR)
    refused("panel_donor_permanently_deferred",
            lambda: DonorPanelStore(store).enrol("D-4", TODAY, actor=ACTOR))
    refused("panel_member_not_found",
            lambda: DonorPanelStore(store).get_membership("D-2"))
    refused("blank_actor", lambda: DonorPanelStore(store).enrol(
        "D-2", TODAY, actor=" "))


def test_coverage_and_summary_from_live_records(store: Store) -> None:
    enrol_typed(store, "D-1", ANTIGEN_ORDER)
    enrol_typed(store, "D-2", ("K", "Fya"))
    donate(store, "D-1", "DON-1", date(2026, 12, 10))
    donate(store, "D-1", "DON-2", date(2025, 1, 10))
    donate(store, "D-2", "DON-3", date(2027, 1, 5))  # after as-of: excluded
    targets = panel.PanelTargets(panel_size=2, negative_per_antigen=1)
    coverage = DonorPanelStore(store).coverage(TODAY, targets)
    rows = {row.antigen: row for row in coverage.by_antigen}
    assert rows["K"].negative_donors == 2
    assert rows["K"].negative_share_of_typed == Fraction(1)
    assert rows["C"].negative_donors == 1
    assert rows["C"].negative_share_of_panel == Fraction(1, 2)
    assert coverage.meets_target and coverage.recruitment_need == 0
    summary = DonorPanelStore(store).summary(TODAY, targets)
    assert summary.active_donors == 1 and summary.activity_rate == Fraction(1, 2)
    assert summary.recent_donations == 1 and summary.never_donated_donors == 1
    assert summary.mean_days_since_last_donation == Fraction(14)
    # Members enrolled after the as-of day are not yet on the panel.
    early = DonorPanelStore(store).summary(date(2026, 12, 20), targets)
    assert early.panel_size == 0 and early.readiness.score == Fraction(0)
