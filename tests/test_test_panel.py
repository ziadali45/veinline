"""Panel definition: required tests per donation type, categories."""

from __future__ import annotations

from conftest import raises_code
from veinline.testing import (
    DONATION_TYPES,
    OPTIONAL_TESTS,
    REQUIRED_PANEL,
    Result,
    Stage,
    TestCategory,
    TestCode,
    required_panel,
)


def test_panel_is_same_for_every_donation_type() -> None:
    for donation_type in DONATION_TYPES:
        panel = required_panel(donation_type)
        assert panel == REQUIRED_PANEL
        assert TestCode.MALARIA_ANTIBODY not in panel
        assert TestCode.ABO_RH_CONFIRMATION in panel and TestCode.ANTIBODY_SCREEN in panel
    assert len(REQUIRED_PANEL) == 9
    assert frozenset({TestCode.MALARIA_ANTIBODY}) == OPTIONAL_TESTS


def test_malaria_flagged_panel_and_unknown_type() -> None:
    flagged = required_panel("plasma_apheresis", malaria_flagged=True)
    assert flagged[-1] is TestCode.MALARIA_ANTIBODY
    assert len(flagged) == 10
    with raises_code("unknown_donation_type"):
        required_panel("cord_blood")


def test_test_categories_and_confirmatory_flags() -> None:
    assert TestCode.ABO_RH_CONFIRMATION.category is TestCategory.GROUPING
    assert TestCode.ABO_RH_CONFIRMATION.confirmatory_applies is False
    assert TestCode.ANTIBODY_SCREEN.category is TestCategory.ANTIBODY
    assert TestCode.ANTIBODY_SCREEN.confirmatory_applies is True
    infectious = [c for c in TestCode if c.category is TestCategory.INFECTIOUS]
    assert len(infectious) == 8
    assert all(c.confirmatory_applies for c in infectious)


def test_enum_parsing_rejects_unknown_values() -> None:
    assert TestCode.parse("hiv-nat") is TestCode.HIV_NAT
    assert Stage.parse("confirmatory") is Stage.CONFIRMATORY
    assert Result.parse("indeterminate") is Result.INDETERMINATE
    with raises_code("unknown_test_code"):
        TestCode.parse("ebv")
    with raises_code("unknown_stage"):
        Stage.parse("final")
    with raises_code("unknown_result"):
        Result.parse("positive")
