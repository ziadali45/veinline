"""Retention edges: validator caps, exact boundaries, empty base."""

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, refused
from retention_helpers import AS_OF, add_donor, at, give
from test_retention_domain import BORN, episode, history
from veinline import retention as rt
from veinline.assessment_store import AssessmentStore
from veinline.deferrals import DeferralKind, DonorDeferral
from veinline.retention_store import RetentionStore
from veinline.store import Store

MOMENT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
NAIVE = datetime(2026, 12, 24, 9, 30)


def snapshot(**changes: object) -> rt.RetentionSnapshot:
    fields: dict[str, object] = {
        "snapshot_id": "SNAP-1", "donor_id": "D-1", "as_of": AS_OF,
        "lifecycle_state": rt.LifecycleState.LAPSED, "risk_score": 57,
        "recency_points": 30, "frequency_points": 20, "deferral_points": 0,
        "distance_points": 7, "distance_band": rt.DistanceBand.UNKNOWN,
        "donation_count": 1, "component_count": 2,
        "first_donation_on": date(2025, 11, 19),
        "last_donation_on": date(2025, 11, 19), "deferral_count": 0,
        "actor": ACTOR, "created_at": MOMENT, "notes": "",
    }
    fields.update(changes)
    return rt.RetentionSnapshot(**fields)  # type: ignore[arg-type]


def test_snapshot_validator_caps_and_dates() -> None:
    assert rt.validate_snapshot(snapshot()).risk_score == 57
    refused("recency_points_out_of_range",
            lambda: rt.validate_snapshot(snapshot(recency_points=41)))
    refused("frequency_points_out_of_range",
            lambda: rt.validate_snapshot(snapshot(frequency_points=26)))
    refused("deferral_points_out_of_range",
            lambda: rt.validate_snapshot(snapshot(deferral_points=21)))
    refused("distance_points_out_of_range",
            lambda: rt.validate_snapshot(snapshot(distance_points=16)))
    refused("component_count_out_of_range",
            lambda: rt.validate_snapshot(snapshot(component_count=-1)))
    refused("snapshot_dates_mismatch", lambda: rt.validate_snapshot(
        snapshot(first_donation_on=date(2025, 11, 20))))
    refused("snapshot_dates_mismatch", lambda: rt.validate_snapshot(
        snapshot(last_donation_on=AS_OF + timedelta(days=1))))
    refused("naive_datetime",
            lambda: rt.validate_snapshot(snapshot(created_at=NAIVE)))
    refused("blank_actor", lambda: rt.validate_snapshot(snapshot(actor=" ")))


def test_campaign_and_target_validator_caps() -> None:
    base = ("RC-1", "Winter", AS_OF)
    refused("min_score_out_of_range", lambda: rt.validate_campaign(
        rt.ReactivationCampaign(*base, 101, 10, 1, ACTOR, MOMENT)))
    refused("target_limit_out_of_range", lambda: rt.validate_campaign(
        rt.ReactivationCampaign(*base, 50, 0, 0, ACTOR, MOMENT)))
    refused("naive_datetime", lambda: rt.validate_campaign(
        rt.ReactivationCampaign(*base, 50, 10, 1, ACTOR, NAIVE)))
    refused("blank_name", lambda: rt.validate_campaign(
        rt.ReactivationCampaign("RC-1", " ", AS_OF, 50, 10, 1, ACTOR, MOMENT)))
    target = ("RC-1", "D-1")
    refused("target_rank_out_of_range", lambda: rt.validate_target(
        rt.CampaignTarget(*target, 0, 57, rt.LifecycleState.LAPSED, (), "S-1")))
    refused("risk_score_out_of_range", lambda: rt.validate_target(
        rt.CampaignTarget(*target, 1, 101, rt.LifecycleState.LAPSED, (), "S-1")))


def test_profile_and_history_validator_edges() -> None:
    refused("naive_datetime", lambda: rt.validate_profile(
        rt.DistanceProfile("D-1", rt.DistanceBand.NEAR, NAIVE, ACTOR)))
    refused("blank_actor", lambda: rt.validate_profile(
        rt.DistanceProfile("D-1", rt.DistanceBand.NEAR, MOMENT, "")))
    future_return = history(episodes=(episode(ended_days_ago=10,
                                              returned_days_ago=-1),))
    refused("future_donation",
            lambda: rt.validate_history(future_return, as_of=AS_OF))
    refused("risk_score_out_of_range", lambda: rt.RiskBand.for_score(101))
    refused("unknown_distance_band", lambda: rt.DistanceBand.parse("orbit"))
    assert rt.CohortGrain.parse("YEAR") is rt.CohortGrain.YEAR
    assert rt.LifecycleState.parse("lapsed") is rt.LifecycleState.LAPSED


def test_cohort_horizon_boundary_is_inclusive() -> None:
    first = date(2026, 6, 25)  # exactly 182 days before AS_OF
    on_edge = rt.DonorHistory("D-1", BORN, (first, AS_OF))
    past_edge = rt.DonorHistory("D-2", BORN, (first, AS_OF))
    curves = rt.cohort_curves((on_edge, past_edge), as_of=AS_OF)
    point = curves[0].points[0]
    assert (point.eligible_donors, point.retained_donors) == (2, 2)
    day_short = rt.DonorHistory("D-3", BORN, (date(2026, 6, 26), AS_OF))
    young = rt.cohort_curves((day_short,), as_of=AS_OF)[0].points[0]
    assert young.eligible_donors == 0 and young.rate is None


def test_return_on_deferral_end_day_counts() -> None:
    member = history(episodes=(episode(ended_days_ago=0, returned_days_ago=0),))
    result = rt.return_after_deferral((member,), as_of=AS_OF)
    assert result.rate == Fraction(1)
    assert result.median_days_to_return == Fraction(0)


def test_targeting_age_boundaries() -> None:
    last = AS_OF - timedelta(days=400)
    for born, expected in ((date(2008, 12, 24), None),
                           (date(2008, 12, 25), "under_minimum_age"),
                           (date(1961, 12, 24), None),
                           (date(1960, 12, 24), "retired")):
        member = rt.DonorHistory("D-1", born, (last,))
        judged = rt.assess_donor(member, as_of=AS_OF)
        assert rt.target_refusal(member, judged) == expected, born


def test_empty_base_reports(store: Store) -> None:
    retention = RetentionStore(store)
    summary = retention.cohort_summary(as_of=AS_OF)
    assert summary.curves == () and summary.donors == 0
    assert summary.returns.rate is None
    assert dict(summary.state_counts)[rt.LifecycleState.NEW] == 0
    report = retention.at_risk(as_of=AS_OF)
    assert report.total == 0 and report.assessments == ()
    refused("no_reactivation_targets", lambda: retention.create_campaign(
        "RC-1", "Nobody", as_of=AS_OF, actor=ACTOR))
    assert retention.list_campaigns() == ()
    assert retention.list_snapshots() == ()


def test_permanent_deferral_history_is_retired(store: Store) -> None:
    add_donor(store, "D-1")
    give(store, "D-1", "DON-1", date(2026, 12, 1), units=2)
    AssessmentStore(store).record_deferral(DonorDeferral(
        "DEF-P", "D-1", DeferralKind.PERMANENT, "medical", AS_OF, ACTOR),
        actor=ACTOR)
    judged = RetentionStore(store).assessments(as_of=AS_OF)[0]
    assert judged.state is rt.LifecycleState.RETIRED
    assert judged.deferral_count == 1
    assert judged.factors.deferral == 8
    assert RetentionStore(store).at_risk(as_of=AS_OF, min_score=0).total == 0


def test_store_paging_and_naive_moment(store: Store) -> None:
    add_donor(store, "D-1")
    give(store, "D-1", "DON-1", date(2025, 1, 1))
    retention = RetentionStore(store)
    for index in range(3):
        retention.snapshot_donor("D-1", as_of=AS_OF, actor=ACTOR,
                                 at=at(AS_OF), snapshot_id=f"SNAP-{index}")
    page = retention.list_snapshots(limit=2, offset=2)
    assert [item.snapshot_id for item in page] == ["SNAP-2"]
    refused("bad_page", lambda: retention.list_snapshots(limit=0))
    refused("naive_datetime", lambda: retention.snapshot_donor(
        "D-1", as_of=AS_OF, actor=ACTOR, at=NAIVE))
    refused("donor_not_found", lambda: retention.get_profile("D-404"))


def test_cli_empty_and_paging_edges(db: Path) -> None:
    cohorts = cli_json(db, 0, "retention", "cohorts", "--as-of", "2026-12-24")
    assert cohorts["cohorts"] == [] and cohorts["donors"] == 0
    assert "states new 0" in cli_text(
        db, 0, "retention", "cohorts", "--as-of", "2026-12-24")
    clear = cli_json(db, 0, "retention", "at-risk", "--as-of", "2026-12-24")
    assert clear["total_at_risk"] == 0
    bad_limit = cli_json(db, 2, "--actor", ACTOR, "retention", "reactivate",
                         "--id", "RC-1", "--name", "Bad", "--limit", "0")
    assert bad_limit["error"] == "limit_out_of_range"
    nobody = cli_json(db, 1, "--actor", ACTOR, "retention", "reactivate",
                      "--id", "RC-1", "--name", "Nobody",
                      "--as-of", "2026-12-24")
    assert nobody["error"] == "no_reactivation_targets"
