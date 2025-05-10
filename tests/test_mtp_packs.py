"""MTP pack composition: exact 1:1:1 and adjunct scheduling."""

from fractions import Fraction

from conftest import refused
from veinline import mtp


def test_standard_pack_is_exactly_balanced() -> None:
    pack = mtp.plan_pack(1)
    assert (pack.red_cells, pack.plasma, pack.platelet_doses) == (6, 6, 1)
    assert pack.platelet_equivalents == 6
    assert Fraction(pack.plasma, pack.red_cells) == Fraction(1)
    assert Fraction(pack.platelet_equivalents, pack.red_cells) == Fraction(1)


def test_cumulative_plan_stays_balanced() -> None:
    plans = mtp.plan_packs(4)
    assert [plan.pack_number for plan in plans] == [1, 2, 3, 4]
    last = plans[-1]
    assert (last.cumulative_red_cells, last.cumulative_plasma,
            last.cumulative_platelet_doses) == (24, 24, 4)
    assert last.cumulative_platelet_equivalents == 24


def test_calcium_schedule_exact_points() -> None:
    calcium = [(due.due_after_red_cells) for due in mtp.adjunct_schedule(3)
               if due.kind is mtp.AdjunctKind.CALCIUM]
    assert calcium == [0, 4, 8, 12, 16]  # with pack 1, then every 4 red cells


def test_fibrinogen_assessed_from_second_pack() -> None:
    first = mtp.adjuncts_for_pack(1)
    assert all(due.kind is mtp.AdjunctKind.CALCIUM for due in first)
    second = mtp.adjuncts_for_pack(2)
    fibrinogen = [due for due in second if due.kind is mtp.AdjunctKind.FIBRINOGEN]
    assert len(fibrinogen) == 1 and fibrinogen[0].due_after_red_cells == 6
    schedule = mtp.adjunct_schedule(3)
    points = [(due.kind.value, due.due_after_red_cells) for due in schedule]
    assert points == sorted(points, key=lambda item: item[1])


def test_pack_numbers_out_of_range_refused() -> None:
    refused("pack_number_out_of_range", lambda: mtp.plan_pack(0))
    refused("pack_number_out_of_range", lambda: mtp.plan_pack(21))
    refused("pack_count_out_of_range", lambda: mtp.plan_packs(0))
