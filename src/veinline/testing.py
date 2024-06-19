"""Laboratory test panel and the per-test result algorithm.

One donation is screened with a fixed panel. Every infectious marker
and the antibody screen follow the same confirmatory algorithm: a
negative initial result is final, a reactive or indeterminate initial
result is repeated in duplicate, any non-negative repeat sends the
test to a confirmatory stage, and the confirmatory result decides.
Grouping (ABO/Rh confirmation) is different: ``negative`` means the
laboratory group agrees with the donation label, ``reactive`` means it
disagrees, and only a later concordant repeat resolves a discrepancy.
Invalid results never count towards any stage; they are recorded for
traceability and the stage is simply performed again.

This module is pure: it interprets a sequence of recorded results and
says what may be recorded next. Persistence and side effects live in
``veinline.testing_store``; release decisions in
``veinline.release_rules``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from veinline.errors import ValidationError
from veinline.validation import parse_enum

# Donation types are owned by the donations area; testing only needs to
# know which panel applies, and every type takes the same panel.
DONATION_TYPES: tuple[str, ...] = (
    "whole_blood",
    "platelet_apheresis",
    "plasma_apheresis",
    "double_red_cells",
)

# A reactive/indeterminate initial result is repeated exactly twice
# before a confirmatory test may be recorded.
REPEAT_DUPLICATE_COUNT = 2


class TestCategory(Enum):
    __test__ = False  # not a pytest test class

    GROUPING = "grouping"
    ANTIBODY = "antibody"
    INFECTIOUS = "infectious"


class TestCode(Enum):
    __test__ = False  # not a pytest test class

    ABO_RH_CONFIRMATION = "abo_rh_confirmation"
    ANTIBODY_SCREEN = "antibody_screen"
    HIV_ANTIGEN_ANTIBODY = "hiv_antigen_antibody"
    HBV_SURFACE_ANTIGEN = "hbv_surface_antigen"
    HBV_NAT = "hbv_nat"
    HCV_ANTIBODY = "hcv_antibody"
    HCV_NAT = "hcv_nat"
    HIV_NAT = "hiv_nat"
    SYPHILIS = "syphilis"
    MALARIA_ANTIBODY = "malaria_antibody"

    @classmethod
    def parse(cls, text: str) -> TestCode:
        return parse_enum(cls, text, field="test_code")

    @property
    def category(self) -> TestCategory:
        return TEST_SPECS[self].category

    @property
    def confirmatory_applies(self) -> bool:
        return TEST_SPECS[self].confirmatory_applies


@dataclass(frozen=True)
class TestSpec:
    category: TestCategory
    confirmatory_applies: bool


def _infectious() -> TestSpec:
    return TestSpec(TestCategory.INFECTIOUS, confirmatory_applies=True)


TEST_SPECS: dict[TestCode, TestSpec] = {
    TestCode.ABO_RH_CONFIRMATION: TestSpec(TestCategory.GROUPING, confirmatory_applies=False),
    TestCode.ANTIBODY_SCREEN: TestSpec(TestCategory.ANTIBODY, confirmatory_applies=True),
    TestCode.HIV_ANTIGEN_ANTIBODY: _infectious(),
    TestCode.HBV_SURFACE_ANTIGEN: _infectious(),
    TestCode.HBV_NAT: _infectious(),
    TestCode.HCV_ANTIBODY: _infectious(),
    TestCode.HCV_NAT: _infectious(),
    TestCode.HIV_NAT: _infectious(),
    TestCode.SYPHILIS: _infectious(),
    TestCode.MALARIA_ANTIBODY: _infectious(),
}

# Grouping and the antibody screen are always performed, and every
# donation type takes the same infectious panel. Malaria antibody is
# the only optional test: it joins the required panel when the donor
# is flagged for malaria risk, and once a malaria result exists on a
# donation the test must be resolved before release either way (the
# schema has no malaria flag column, so recording the test is the flag).
REQUIRED_PANEL: tuple[TestCode, ...] = tuple(
    code for code in TestCode if code is not TestCode.MALARIA_ANTIBODY
)
OPTIONAL_TESTS: frozenset[TestCode] = frozenset({TestCode.MALARIA_ANTIBODY})


def required_panel(donation_type: str, *, malaria_flagged: bool = False) -> tuple[TestCode, ...]:
    """Panel that must be resolved before a donation may be released."""
    if donation_type not in DONATION_TYPES:
        valid = ", ".join(DONATION_TYPES)
        raise ValidationError(
            f"unknown donation type {donation_type!r}; expected one of {valid}",
            code="unknown_donation_type",
        )
    if malaria_flagged:
        return (*REQUIRED_PANEL, TestCode.MALARIA_ANTIBODY)
    return REQUIRED_PANEL


class Stage(Enum):
    INITIAL = "initial"
    REPEAT = "repeat"
    CONFIRMATORY = "confirmatory"

    @classmethod
    def parse(cls, text: str) -> Stage:
        return parse_enum(cls, text, field="stage")


class Result(Enum):
    NEGATIVE = "negative"
    REACTIVE = "reactive"
    INDETERMINATE = "indeterminate"
    INVALID = "invalid"

    @classmethod
    def parse(cls, text: str) -> Result:
        return parse_enum(cls, text, field="result")
