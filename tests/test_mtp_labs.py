"""MTP lab targets and deactivation criteria at their exact lines."""

from fractions import Fraction

from conftest import refused
from veinline import mtp

ON_TARGET = mtp.LabPanel(70, 50, Fraction(3, 2), Fraction(3, 2), Fraction(11, 10))


def panel(**changes: object) -> mtp.LabPanel:
    values: dict[str, object] = {
        "haemoglobin_g_l": 90, "platelets_10e9_l": 80, "fibrinogen_g_l": Fraction(2),
        "inr": Fraction(6, 5), "ionised_calcium_mmol_l": Fraction(6, 5)}
    values.update(changes)
    return mtp.LabPanel(**values)  # type: ignore[arg-type]


def test_panel_exactly_on_every_target_is_compliant() -> None:
    verdict = mtp.evaluate_labs(ON_TARGET)
    assert verdict.compliant is True and verdict.findings == ()


def test_each_missed_target_names_its_action() -> None:
    verdict = mtp.evaluate_labs(mtp.LabPanel(69, 49, Fraction(7, 5), Fraction(8, 5),
                                             Fraction(1)))
    assert verdict.compliant is False
    assert [(f.code, f.action) for f in verdict.findings] == [
        ("haemoglobin_below_70", "red_cells"), ("platelets_below_50", "platelets"),
        ("fibrinogen_below_1_5", "fibrinogen"), ("inr_above_1_5", "plasma"),
        ("ionised_calcium_below_1_1", "calcium")]


def test_parse_exact_and_implausible_panel_refused() -> None:
    assert mtp.parse_exact("1.5", "fibrinogen_g_l") == Fraction(3, 2)
    assert mtp.parse_exact("0.1", "inr") == Fraction(1, 10)
    refused("bad_inr", lambda: mtp.parse_exact("soon", "inr"))
    refused("haemoglobin_g_l_out_of_range", lambda: mtp.evaluate_labs(panel(haemoglobin_g_l=5)))
    refused("fibrinogen_g_l_out_of_range",
            lambda: mtp.evaluate_labs(panel(fibrinogen_g_l=Fraction(0))))
    refused("ionised_calcium_mmol_l_out_of_range",
            lambda: mtp.evaluate_labs(panel(ionised_calcium_mmol_l=Fraction(3))))


def test_deactivation_ready_when_controlled_and_recovered() -> None:
    verdict = mtp.assess_deactivation(bleeding_controlled=True, systolic_bp=110,
                                      heart_rate=90, labs=ON_TARGET)
    assert verdict.ready is True and verdict.unmet == ()
    assert verdict.shock_index == Fraction(9, 11)


def test_deactivation_unmet_reasons_all_reported() -> None:
    verdict = mtp.assess_deactivation(bleeding_controlled=False, systolic_bp=95,
                                      heart_rate=115, labs=panel(platelets_10e9_l=30))
    assert verdict.ready is False
    assert verdict.unmet == ("bleeding_not_controlled", "systolic_bp_below_100",
                             "heart_rate_at_or_above_110", "shock_index_at_or_above_0_9",
                             "platelets_below_50")


def test_deactivation_shock_index_line_is_exclusive() -> None:
    # 99/110 is exactly 0.9: pressure and rate pass, the index does not.
    verdict = mtp.assess_deactivation(bleeding_controlled=True, systolic_bp=110,
                                      heart_rate=99)
    assert verdict.shock_index == Fraction(9, 10)
    assert verdict.unmet == ("shock_index_at_or_above_0_9",)
