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
