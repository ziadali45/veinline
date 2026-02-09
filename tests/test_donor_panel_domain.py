"""Domain: panel targets, qualification, per-antigen coverage rows."""

from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import refused
from veinline import donor_panel as panel
from veinline.blood import BloodGroup
from veinline.phenotypes import DonorPhenotype

DAY = date(2026, 12, 24)
ALL = ("C", "c", "E", "e", "K", "k", "Fya", "Fyb", "Jka", "Jkb", "S", "s", "M", "N",
       "Lea", "Leb")


def member(donor_id: str, negative: tuple[str, ...], **kw: object) -> panel.PanelMember:
    positive = tuple(name for name in ALL if name not in negative)
    return panel.PanelMember(donor_id=donor_id, blood_group=BloodGroup.O_NEG,
                             negative_antigens=negative, positive_antigens=positive,
                             enrolled_on=kw.pop("enrolled_on", date(2026, 1, 5)),  # type: ignore[arg-type]
                             **kw)  # type: ignore[arg-type]


def test_targets_validation_exact() -> None:
    assert panel.validate_targets(panel.PanelTargets()).panel_size == 200
    refused("panel_size_target_out_of_range",
            lambda: panel.validate_targets(panel.PanelTargets(panel_size=0)))
    refused("typed_share_target_not_exact", lambda: panel.validate_targets(
        panel.PanelTargets(typed_share=0.9)))  # type: ignore[arg-type]
    refused("implausible_readiness_target", lambda: panel.validate_targets(
        panel.PanelTargets(readiness=Fraction(0))))


def test_qualification_floor_and_permanent_deferral() -> None:
    shallow = DonorPhenotype("D-1", ("K",), ("C", "c"),
                             datetime(2026, 12, 20, tzinfo=timezone.utc))
    refused("panel_donor_under_typed",
            lambda: panel.require_panel_qualification(shallow, permanently_deferred=False))
    deep = DonorPhenotype("D-1", ALL[:8], (),
                          datetime(2026, 12, 20, tzinfo=timezone.utc))
    panel.require_panel_qualification(deep, permanently_deferred=False)
    refused("panel_donor_permanently_deferred",
            lambda: panel.require_panel_qualification(deep, permanently_deferred=True))


def test_coverage_exact_fractions_and_recruitment_need() -> None:
    members = (member("D-1", ("K", "Fya")), member("D-2", ("K",)),
               member("D-3", ()), member("D-4", ("Fya",)))
    targets = panel.PanelTargets(panel_size=6, negative_per_antigen=3,
                                 typed_share=Fraction(1))
    report = panel.panel_coverage(members, DAY, targets)
    rows = {row.antigen: row for row in report.by_antigen}
    assert report.panel_size == 4 and report.panel_shortfall == 2
    assert rows["K"].typed_share == Fraction(1)
    assert rows["K"].negative_share_of_typed == Fraction(1, 2)
    assert rows["K"].negative_share_of_panel == Fraction(1, 2)
    assert rows["K"].shortfall == 1 and rows["K"].recruitment_need == 2
    assert rows["Fya"].recruitment_need == 2
    # C has no observed negative: need is null, never fabricated.
    assert rows["C"].recruitment_need is None
    assert report.recruitment_need is None
    assert not report.meets_target
    assert report.reason_codes == ("panel_below_size_target",
                                   "antigen_coverage_below_target",
                                   "targeted_recruitment_required")
    assert set(report.below_target) == set(ALL)


def test_coverage_meets_target_and_need_is_max_not_sum() -> None:
    members = tuple(member(f"D-{n}", ALL) for n in range(1, 5))
    targets = panel.PanelTargets(panel_size=4, negative_per_antigen=4)
    report = panel.panel_coverage(members, DAY, targets)
    assert report.meets_target and report.recruitment_need == 0
    assert report.reason_codes == ()
    short = panel.panel_coverage(members[:3], DAY, targets)
    # Each antigen needs ceil(1 * 3/3) = 1 typed recruit; one recruit
    # closes every gap, so the need is 1, not 16.
    assert short.recruitment_need == 1 and short.panel_shortfall == 1


def test_empty_panel_coverage_is_exact_zero() -> None:
    report = panel.panel_coverage((), DAY, panel.PanelTargets())
    row = report.by_antigen[0]
    assert report.panel_size == 0 and row.typed_share is None
    assert row.negative_share_of_typed is None and row.shortfall == 10
    assert report.recruitment_need is None and not report.meets_target


def test_summary_retention_activity_and_readiness_exact() -> None:
    members = (
        member("D-1", ALL, last_donation_on=date(2026, 12, 1),
               recent_donations=2, total_donations=9),
        member("D-2", ALL, last_donation_on=date(2026, 6, 24),
               recent_donations=1, total_donations=3),
        member("D-3", ALL, enrolled_on=date(2025, 1, 1),
               last_donation_on=date(2025, 6, 1), total_donations=4),
        member("D-4", ALL, enrolled_on=date(2026, 12, 20)),
    )
    targets = panel.PanelTargets(panel_size=4, negative_per_antigen=4)
    summary = panel.panel_summary(members, DAY, targets)
    assert summary.panel_size == 4 and summary.recruitable_donors == 4
    assert summary.active_donors == 2 and summary.activity_rate == Fraction(1, 2)
    # D-3 lapsed (joined and last gave before the window); D-4 is new.
    assert summary.retained_donors == 3
    assert summary.retention_rate == Fraction(3, 4)
    assert summary.never_donated_donors == 1
    assert summary.donations_per_member == Fraction(3, 4)
    assert summary.mean_typed_antigens == Fraction(16)
    assert summary.mean_negative_antigens == Fraction(16)
    assert summary.extensively_typed_donors == 4 and summary.rare_donors == 4
    assert summary.by_blood_group[0] == ("O-", 4)
    # Antigen and size attain 1; activity 1/2 over 1/2 attains 1;
    # retention 3/4 over 9/10 attains 5/6.
    assert summary.readiness.antigen_attainment == Fraction(1)
    assert summary.readiness.retention_attainment == Fraction(5, 6)
    expected = Fraction(1, 2) + Fraction(1, 5) + Fraction(3, 20) \
        + Fraction(3, 20) * Fraction(5, 6)
    assert summary.readiness.score == expected == Fraction(39, 40)
    assert summary.readiness.band == "ready" and summary.meets_target
    assert summary.reason_codes == ()


def test_summary_below_target_reasons_and_deferral() -> None:
    members = (member("D-1", ("K",), permanently_deferred=True),)
    summary = panel.panel_summary(members, DAY, panel.PanelTargets())
    assert summary.recruitable_donors == 0 and summary.retained_donors == 0
    assert summary.readiness.band == "not_ready"
    assert "search_readiness_below_target" in summary.reason_codes
    assert not summary.meets_target
    deferred = member("D-2", ALL, deferred_until=date(2027, 2, 1))
    assert not deferred.recruitable_on(DAY)
    assert deferred.recruitable_on(date(2027, 2, 1))


def test_empty_summary_rates_are_null() -> None:
    summary = panel.panel_summary((), DAY, panel.PanelTargets())
    assert summary.panel_size == 0 and summary.activity_rate is None
    assert summary.retention_rate is None and summary.mean_typed_antigens is None
    assert summary.mean_days_since_last_donation is None
    assert summary.readiness.score == Fraction(0)


def test_membership_from_phenotype_freezes_depth() -> None:
    phenotype = DonorPhenotype(" D-9 ", ALL[:10], ALL[10:12],
                               datetime(2026, 12, 20, tzinfo=timezone.utc))
    record = panel.membership_from_phenotype(phenotype, DAY, actor=" nurse-1 ",
                                             notes=" drive ")
    assert record.donor_id == "D-9" and record.actor == "nurse-1"
    assert record.typed_count_at_enrolment == 12
    assert record.negative_count_at_enrolment == 10 and record.notes == "drive"
