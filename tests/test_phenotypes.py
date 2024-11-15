"""Domain tests for donor phenotyping."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import NOW, refused
from veinline.orders import KNOWN_ANTIGENS
from veinline.phenotypes import (
    ANTIGEN_ORDER,
    DonorPhenotype,
    PhenotypeMethod,
    matches_antigen_requirements,
    phenotype_completeness,
    validate_phenotype,
)


def phenotype(negative: tuple[str, ...] = ("K", "c"), positive: tuple[str, ...] = ("E",),
              **overrides: object) -> DonorPhenotype:
    fields: dict[str, object] = {"donor_id": "D-1", "negative_antigens": negative,
                                 "positive_antigens": positive, "tested_at": NOW}
    fields.update(overrides)
    return DonorPhenotype(**fields)  # type: ignore[arg-type]


def test_antigen_order_covers_exactly_the_known_list() -> None:
    assert set(ANTIGEN_ORDER) == KNOWN_ANTIGENS
    assert len(ANTIGEN_ORDER) == len(KNOWN_ANTIGENS)


def test_validate_normalises_order_whitespace_and_notes() -> None:
    checked = validate_phenotype(phenotype((" c ", "K"), ("Fya", "E"), notes=" panel A "))
    assert checked.negative_antigens == ("c", "K")
    assert checked.positive_antigens == ("E", "Fya")
    assert checked.typed_antigens == ("c", "E", "K", "Fya")
    assert checked.notes == "panel A"
    assert checked.method is PhenotypeMethod.SEROLOGY
    assert checked.is_negative("K") and not checked.is_negative("E")


@pytest.mark.parametrize(("candidate", "code"), [
    (phenotype(("Kell",)), "unknown_antigen"),
    (phenotype(("K", "K")), "duplicate_antigen_result"),
    (phenotype(("K",), ("K",)), "antigen_result_conflict"),
    (phenotype((), ()), "phenotype_without_results"),
    (phenotype(donor_id="  "), "blank_donor_id"),
    (phenotype(tested_at=datetime(2026, 12, 24, 9, 30)), "naive_datetime"),
])
def test_validate_refusals(candidate: DonorPhenotype, code: str) -> None:
    refused(code, lambda: validate_phenotype(candidate))


def test_bombay_marker_alone_is_a_recordable_phenotype() -> None:
    checked = validate_phenotype(phenotype((), (), bombay=True,
                                           method=PhenotypeMethod.GENOTYPE))
    assert checked.bombay and checked.typed_antigens == ()


def test_method_parsing() -> None:
    assert PhenotypeMethod.parse("genotype") is PhenotypeMethod.GENOTYPE
    refused("unknown_phenotype_method", lambda: PhenotypeMethod.parse("pcr"))


def test_completeness_counts_typed_against_the_panel() -> None:
    partial = phenotype_completeness(validate_phenotype(phenotype()))
    assert (partial.typed, partial.total, partial.percent, partial.complete) == (3, 16, 18.8, False)
    assert partial.missing[:3] == ("C", "e", "k") and "K" not in partial.missing
    full = validate_phenotype(phenotype(ANTIGEN_ORDER[:8], ANTIGEN_ORDER[8:]))
    complete = phenotype_completeness(full)
    assert (complete.typed, complete.percent, complete.complete, complete.missing) == \
        (16, 100.0, True, ())


def test_matching_requires_tested_negatives() -> None:
    checked = validate_phenotype(phenotype(("K", "c", "Fya"), ("E",)))
    assert matches_antigen_requirements(checked, ("K", "Fya"))
    assert matches_antigen_requirements(checked, ())
    assert not matches_antigen_requirements(checked, ("K", "Jka"))  # untyped never matches
    assert not matches_antigen_requirements(checked, ("E",))  # typed positive
    refused("unknown_antigen", lambda: matches_antigen_requirements(checked, ("Xg",)))
