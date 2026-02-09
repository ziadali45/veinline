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
                             enrolled_on=date(2026, 1, 5), **kw)  # type: ignore[arg-type]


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
