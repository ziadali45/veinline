"""Domain tests for donor phenotyping."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import NOW, refused
from veinline.blood import BloodGroup
from veinline.orders import KNOWN_ANTIGENS
from veinline.phenotypes import (
    ANTIGEN_ORDER,
    AntigenCoverage,
    DonorPhenotype,
    PhenotypeCoverage,
    PhenotypedDonor,
    PhenotypeMethod,
    classify_rare,
    matches_antigen_requirements,
    phenotype_completeness,
    validate_phenotype,
)


def phenotype(negative: tuple[str, ...] = ("K", "c"), positive: tuple[str, ...] = ("E",), *,
              donor_id: str = "D-1", tested_at: datetime = NOW,
              method: PhenotypeMethod = PhenotypeMethod.SEROLOGY, bombay: bool = False,
              notes: str = "") -> DonorPhenotype:
    return DonorPhenotype(donor_id=donor_id, negative_antigens=negative,
                          positive_antigens=positive, tested_at=tested_at, method=method,
                          bombay=bombay, notes=notes)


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


@pytest.mark.parametrize(("negative", "positive", "bombay", "reasons"), [
    (("Fya", "Fyb"), (), False, ("fy_a_b_negative",)),
    (("Jka", "Jkb"), (), False, ("jk_a_b_negative",)),
    (("S", "s"), (), False, ("s_s_negative",)),
    (("K", "c"), ("E",), False, ("k_negative_rh_pattern",)),
    (("K", "E"), ("c",), False, ("k_negative_rh_pattern",)),
    (("K",), ("c", "E"), False, ()),  # K-negative alone is common, not rare
    (("Fya",), (), False, ()),  # Fyb untyped: double-negative not established
    ((), (), True, ("bombay",)),
    (("C", "e", "k", "M", "N"), (), False, ("multiple_antigen_negative",)),
    (("Fya", "Fyb", "Jka", "Jkb", "K", "c"), (), True,
     ("bombay", "fy_a_b_negative", "jk_a_b_negative", "k_negative_rh_pattern",
      "multiple_antigen_negative")),
])
def test_rare_classification_rules(negative: tuple[str, ...], positive: tuple[str, ...],
                                   bombay: bool, reasons: tuple[str, ...]) -> None:
    result = classify_rare(validate_phenotype(phenotype(negative, positive, bombay=bombay)))
    assert result.reasons == reasons
    assert result.is_rare is bool(reasons)
    assert len(result.labels) == len(reasons)


def test_rare_labels_are_clinical_spellings() -> None:
    result = classify_rare(validate_phenotype(phenotype(("Fya", "Fyb", "S", "s"), ())))
    assert result.labels == ("Fy(a-b-)", "S-s-")


def test_phenotyped_donor_and_coverage_percents() -> None:
    checked = validate_phenotype(phenotype(("Fya", "Fyb"), ()))
    entry = PhenotypedDonor(donor_id="D-1", blood_group=BloodGroup.O_NEG, active=True,
                            phenotype=checked, classification=classify_rare(checked))
    assert entry.classification.is_rare and entry.active
    antigen = AntigenCoverage("K", typed_donors=3, negative_donors=2, active_donors=8)
    assert antigen.percent_typed == 37.5
    assert AntigenCoverage("K", 0, 0, 0).percent_typed == 0.0
    coverage = PhenotypeCoverage(active_donors=8, typed_donors=2, rare_donors=1,
                                 by_antigen=(antigen,))
    assert coverage.percent == 25.0
    assert PhenotypeCoverage(0, 0, 0, ()).percent == 0.0
