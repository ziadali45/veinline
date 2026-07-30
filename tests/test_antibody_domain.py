"""Antibody investigation: dosage rule-out, 3+3 identification."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from conftest import raises_code
from veinline import antibody as ab


def case(**changes: object) -> ab.InvestigationCase:
    values: dict[str, object] = {
        "case_id": "AB-1", "patient_ref": "PAT-9", "sample_id": "SMP-1",
        "screen_result": ab.ScreenResult.POSITIVE,
        "opened_on": date(2027, 1, 10)}
    values.update(changes)
    return ab.InvestigationCase(**values)  # type: ignore[arg-type]


def cell(cell_id: str, homozygous: tuple[str, ...] = (),
         heterozygous: tuple[str, ...] = (), grade: int = 0,
         **changes: object) -> ab.PanelCell:
    values: dict[str, object] = {
        "case_id": "AB-1", "cell_id": cell_id,
        "homozygous_antigens": homozygous,
        "heterozygous_antigens": heterozygous, "grade": grade}
    values.update(changes)
    return ab.PanelCell(**values)  # type: ignore[arg-type]


def anti_k_panel() -> tuple[ab.PanelCell, ...]:
    """Crafted panel: anti-K identified, anti-Jka not excluded.

    Cell 4 carries Jka in single dose and does not react: under the
    dosage rule that must not rule anti-Jka out. Cell 7 carries E in
    single dose and does not react: E is not dosage-sensitive, so
    anti-E is ruled out by that same kind of cell.
    """
    return (
        cell("1", ("K",), ("C", "e"), 3),
        cell("2", ("K", "Jka"), ("E",), 2),
        cell("3", (), ("K", "c"), 2),
        cell("4", ("c", "e"), ("Jka",), 0),
        cell("5", ("D", "C"), (), 0),
        cell("6", ("Fya", "S"), ("M",), 0),
        cell("7", (), ("E", "Lea"), 0),
        cell("8", ("k", "Lub"), ("P1",), 0),
        cell("9", ("Jkb",), ("Fyb",), 0),
        cell("10", ("s", "N"), ("Lua",), 0),
        cell("11", ("Leb", "Xga"), ("Kpa",), 0),
    )


def test_exact_rule_out_set_and_identification() -> None:
    analysis = ab.analyse_panel(anti_k_panel())
    assert analysis.ruled_out == (
        "D", "C", "c", "E", "e", "k", "Kpa", "Fya", "Jkb", "S", "s",
        "N", "P1", "Lea", "Leb", "Lua", "Lub", "Xga")
    assert analysis.candidates == ("K", "Jka")
    assert analysis.unexcluded == ("Cw", "K", "Fyb", "Jka", "M")
    assert analysis.identified == ("K",)
    assert analysis.probable == ()
    assert analysis.unexplained_cells == ()
    assert analysis.reactive_cells == 3 and analysis.total_cells == 11
    assert analysis.reason_codes == ()
    kell = analysis.evidence_for("K")
    assert kell.specificity == "anti-K"
    assert kell.verdict is ab.Verdict.IDENTIFIED
    assert kell.meets_three_plus_three and kell.perfect
    assert kell.p_value == Fraction(1, 165)
    kidd = analysis.evidence_for("Jka")
    assert kidd.verdict is ab.Verdict.POSSIBLE and not kidd.ruled_out
    assert kidd.rule_out_cells == () and kidd.dosage_effect
    assert analysis.evidence_for("E").rule_out_cells == ("7",)
    assert analysis.evidence_for("Fya").rule_out_cells == ("6",)
    assert analysis.evidence_for("M").verdict is ab.Verdict.UNEXCLUDED
    assert analysis.evidence_for("Cw").verdict is ab.Verdict.UNEXCLUDED


def test_homozygous_nonreactive_cell_rules_out_dosage_specificity() -> None:
    panel = (*anti_k_panel(), cell("12", ("Jka", "Fyb", "M"), (), 0))
    analysis = ab.analyse_panel(panel)
    assert analysis.evidence_for("Jka").rule_out_cells == ("12",)
    assert analysis.candidates == ("K",)
    assert analysis.unexcluded == ("Cw", "K")


def test_probable_short_of_three_plus_three() -> None:
    panel = (cell("1", ("K",), (), 2), cell("2", (), ("K",), 3),
             cell("3", ("c",), (), 0), cell("4", ("e",), (), 0))
    analysis = ab.analyse_panel(panel)
    assert analysis.probable == ("K",) and analysis.identified == ()
    assert analysis.evidence_for("K").p_value == Fraction(1, 6)


def test_unexplained_and_multiple_and_enzyme_reasons() -> None:
    # K and E travel together on every reactive cell, so both meet
    # 3+3; two specificities identified at once is named, not hidden.
    together = tuple(cell(str(n), ("K", "E"), (), 2) for n in range(1, 4))
    together += tuple(cell(str(n), ("c",), (), 0) for n in range(4, 7))
    analysis = ab.analyse_panel(together)
    assert analysis.identified == ("E", "K")
    assert "multiple_antibodies_identified" in analysis.reason_codes
    enzyme = ab.analyse_panel((
        cell("1", ("Fya",), (), 2, enzyme_grade=0),
        cell("2", ("c",), (), 0, enzyme_grade=2),
        cell("3", ("e",), (), 0)))
    assert "enzyme_only_reactivity" in enzyme.reason_codes
    assert "enzyme_destroyed_pattern" in enzyme.reason_codes
    stray = ab.analyse_panel((
        cell("1", ("K",), (), 2), cell("2", ("K",), (), 0)))
    assert stray.unexplained_cells == ("1",)
    assert "unexplained_reactive_cells" in stray.reason_codes


def test_empty_and_nonreactive_panels() -> None:
    empty = ab.analyse_panel(())
    assert empty.total_cells == 0 and empty.reason_codes == ("panel_empty",)
    quiet = ab.analyse_panel((cell("1", ("K", "Jka"), (), 0),))
    assert quiet.reason_codes == ("panel_nonreactive",)
    assert quiet.candidates == () and "K" in quiet.ruled_out
    with raises_code("duplicate_panel_cell"):
        ab.analyse_panel((cell("1", ("K",)), cell("1", ("E",))))


def test_fisher_exact_boundaries() -> None:
    assert ab.fisher_exact_p(3, 0, 0, 3) == Fraction(1, 20)
    assert ab.fisher_exact_p(4, 0, 0, 4) == Fraction(1, 70)
    assert ab.fisher_exact_p(0, 3, 3, 0) == Fraction(1)
    assert ab.fisher_exact_p(2, 0, 0, 0) == Fraction(1)
    assert ab.fisher_exact_p(0, 0, 0, 0) == Fraction(1)


def test_case_status_machine() -> None:
    opened = ab.validate_case(case())
    assert opened.status.accepts_cells and not opened.status.is_final
    working = ab.move_case(opened, ab.CaseStatus.INVESTIGATING,
                           on=date(2027, 1, 10))
    concluded = ab.move_case(working, ab.CaseStatus.CONCLUDED,
                             on=date(2027, 1, 11))
    closed = ab.move_case(concluded, ab.CaseStatus.CLOSED,
                          on=date(2027, 1, 12))
    assert closed.closed_on == date(2027, 1, 12) and closed.status.is_final
    with raises_code("invalid_antibody_case_transition"):
        ab.move_case(closed, ab.CaseStatus.INVESTIGATING, on=date(2027, 1, 13))
    with raises_code("invalid_antibody_case_transition"):
        ab.move_case(opened, ab.CaseStatus.CLOSED, on=date(2027, 1, 10))
    reopened = ab.move_case(
        ab.move_case(working, ab.CaseStatus.INCONCLUSIVE, on=date(2027, 1, 11)),
        ab.CaseStatus.INVESTIGATING, on=date(2027, 1, 12))
    assert reopened.status is ab.CaseStatus.INVESTIGATING
    cancelled = ab.move_case(opened, ab.CaseStatus.CANCELLED,
                             on=date(2027, 1, 10))
    assert cancelled.closed_on == date(2027, 1, 10)


def test_case_and_cell_validation_refusals() -> None:
    with raises_code("antibody_closed_before_opened"):
        ab.validate_case(case(closed_on=date(2027, 1, 9)))
    with raises_code("antibody_closed_on_required"):
        ab.validate_case(case(status=ab.CaseStatus.CLOSED))
    with raises_code("antibody_closed_before_opened"):
        ab.move_case(case(status=ab.CaseStatus.CONCLUDED),
                     ab.CaseStatus.CLOSED, on=date(2027, 1, 9))
    with raises_code("invalid_case_id"):
        ab.validate_case(case(case_id="bad id!"))
    with raises_code("antibody_dose_conflict"):
        ab.validate_cell(cell("1", ("K",), ("K",)))
    with raises_code("antibody_cell_profile_empty"):
        ab.validate_cell(cell("1"))
    with raises_code("antibody_grade_out_of_range"):
        ab.validate_cell(cell("1", ("K",), (), 5))
    with raises_code("antibody_grade_out_of_range"):
        ab.validate_cell(cell("1", ("K",), (), 0, enzyme_grade=-1))
    with raises_code("unknown_antigen"):
        ab.validate_cell(cell("1", ("Zz",)))
    with raises_code("duplicate_antigen"):
        ab.validate_cell(cell("1", ("K", "K")))
    checked = ab.validate_cell(cell("1", ("Jka", "K"), ("C",), 2))
    assert checked.homozygous_antigens == ("K", "Jka")
    assert checked.dose("K") == 2 and checked.dose("C") == 1
    assert checked.dose("E") == 0 and checked.reactive


def test_conclusion_derives_significance_and_requirements() -> None:
    concluded = ab.build_conclusion(case(), ("Lea", "K", "Jka"),
                                    on=date(2027, 1, 12), actor=" nurse-1 ")
    assert concluded.specificities == ("K", "Jka", "Lea")
    assert concluded.clinically_significant
    assert concluded.antigen_negative_required == ("K", "Jka")
    assert concluded.actor == "nurse-1"
    cold = ab.build_conclusion(case(), ("Lea", "P1"), on=date(2027, 1, 12))
    assert not cold.clinically_significant
    assert cold.antigen_negative_required == ()
    empty = ab.build_conclusion(case(), (), on=date(2027, 1, 12))
    assert empty.specificities == () and not empty.clinically_significant
    with raises_code("antibody_concluded_before_opened"):
        ab.build_conclusion(case(), ("K",), on=date(2027, 1, 9))
    assert ab.is_clinically_significant("K")
    assert not ab.is_clinically_significant("Lea")
    assert ab.specificity_name("Fya") == "anti-Fya"
    with raises_code("unknown_antigen"):
        ab.specificity_name("Zz")


def test_history_validation() -> None:
    record = ab.validate_history(ab.HistoricalAntibody(
        history_id="HIST-1", patient_ref="PAT-9", specificity="K",
        first_identified_on=date(2020, 5, 1), source_case_id="AB-0"))
    assert record.clinically_significant
    with raises_code("unknown_antigen"):
        ab.validate_history(ab.HistoricalAntibody(
            history_id="HIST-2", patient_ref="PAT-9", specificity="Zz",
            first_identified_on=date(2020, 5, 1)))


@pytest.mark.parametrize("text", ["positive", "negative", "inconclusive"])
def test_screen_result_parses(text: str) -> None:
    assert ab.ScreenResult.parse(text).value == text
