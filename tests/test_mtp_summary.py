"""MTP cumulative summary: exact ratios, wastage, and return rates."""

from fractions import Fraction

from conftest import NOW
from veinline import mtp


def pack(number: int, rbc: tuple[int, int], plasma: tuple[int, int],
         platelets: tuple[int, int], **extra: int) -> mtp.PackIssue:
    """Pack from (issued, transfused) pairs plus returned/wasted extras."""
    return mtp.PackIssue(
        pack_id=f"MTP-1-P{number}", activation_id="MTP-1", pack_number=number,
        issued_at=NOW, issued_by="nurse-1", rbc_issued=rbc[0], plasma_issued=plasma[0],
        platelet_doses_issued=platelets[0], rbc_transfused=rbc[1],
        plasma_transfused=plasma[1], platelet_doses_transfused=platelets[1], **extra)


def test_standard_pack_summary_is_exactly_one_to_one() -> None:
    summary = mtp.summarise_packs((pack(1, (6, 6), (6, 6), (1, 1)),))
    assert summary.plasma_ratio == Fraction(1)
    assert summary.platelet_ratio == Fraction(1)
    assert summary.platelet_equivalents_transfused == 6
    assert summary.ratio_compliant is True
    assert summary.wastage_rate == Fraction(0) and summary.return_rate == Fraction(0)
    assert summary.calcium_doses_due == 2  # with pack, after 4th red cell
    assert summary.fibrinogen_assessments_due == 0


def test_ratio_band_edges_and_breaches() -> None:
    edge = mtp.summarise_packs((pack(1, (4, 4), (2, 2), (1, 1)),))
    assert edge.plasma_ratio == Fraction(1, 2) and edge.platelet_ratio == Fraction(3, 2)
    assert edge.ratio_compliant is True
    red_only = mtp.summarise_packs((pack(1, (6, 6), (6, 0), (1, 0)),))
    assert red_only.plasma_ratio == Fraction(0) and red_only.ratio_compliant is False
    plasma_heavy = mtp.summarise_packs((pack(1, (2, 2), (6, 6), (1, 1)),))
    assert plasma_heavy.plasma_ratio == Fraction(3)
    assert plasma_heavy.ratio_compliant is False


def test_wastage_return_and_unaccounted_exact() -> None:
    packs = (pack(1, (6, 4), (6, 6), (1, 1), rbc_returned=1, rbc_wasted=1),
             pack(2, (6, 6), (6, 5), (1, 0), plasma_wasted=1,
                  platelet_doses_returned=1))
    summary = mtp.summarise_packs(packs)
    assert summary.pack_count == 2
    assert summary.wastage_rate == Fraction(2, 26) == Fraction(1, 13)
    assert summary.return_rate == Fraction(2, 26)
    assert summary.unaccounted == 0
    assert summary.plasma_ratio == Fraction(11, 10)
    assert summary.platelet_ratio == Fraction(3, 5)
    assert summary.ratio_compliant is True
    assert summary.calcium_doses_due == 3 and summary.fibrinogen_assessments_due == 1
    partial = mtp.summarise_packs((pack(1, (6, 4), (6, 6), (1, 1)),))
    assert partial.red_cells.unaccounted == 2 and partial.unaccounted == 2


def test_no_packs_or_no_red_cells_has_no_ratio() -> None:
    empty = mtp.summarise_packs(())
    assert empty.plasma_ratio is None and empty.ratio_compliant is False
    assert empty.wastage_rate is None and empty.calcium_doses_due == 0
    plasma_only = mtp.summarise_packs((pack(1, (0, 0), (2, 2), (0, 0)),))
    assert plasma_only.platelet_ratio is None
    assert plasma_only.ratio_compliant is False
