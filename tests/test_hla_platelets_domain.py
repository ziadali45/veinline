"""HLA platelet domain: typing, antibody specificities, exact PRA."""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction

from conftest import refused
from veinline.hla_platelets import (
    AntibodyPanel,
    PlateletHlaTyping,
    Sensitisation,
    antigen_of,
    check_specificities_not_self,
    parse_platelet_typing,
    parse_specificities,
    validate_antibody_panel,
    validate_platelet_typing,
)

AT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def panel(**changes: object) -> AntibodyPanel:
    values: dict[str, object] = {
        "panel_id": "AB-1", "patient_ref": "P-1", "specificities": ("B44", "A2"),
        "panel_reactive": 45, "panel_total": 90, "tested_at": AT,
    }
    values.update(changes)
    return AntibodyPanel(**values)  # type: ignore[arg-type]


def test_typing_canonicalises_sorts_and_derives_antigens() -> None:
    typing = parse_platelet_typing("03:01,A*02:01", "B*44:02,07:02")
    assert typing.a == ("A*02:01", "A*03:01")
    assert typing.b == ("B*07:02", "B*44:02")
    assert typing.antigens == ("A2", "A3", "B7", "B44")
    assert typing.describe() == "A A*02:01/A*03:01 B B*07:02/B*44:02"
    assert antigen_of("B*15:01") == "B15"


def test_homozygous_typing_expresses_one_antigen_at_that_locus() -> None:
    typing = validate_platelet_typing(PlateletHlaTyping(
        a=("A*02:01", "A*02:05"), b=("B*44:02", "B*44:03")))
    assert typing.antigens == ("A2", "B44")


def test_off_panel_and_wrong_locus_alleles_are_refused() -> None:
    refused("unknown_hla_allele", lambda: parse_platelet_typing("99:01,02:01", "07:02,44:02"))
    refused("hla_locus_mismatch", lambda: parse_platelet_typing("B*07:02,02:01", "07:02,44:02"))
    refused("malformed_hla_typing", lambda: parse_platelet_typing("02:01", "07:02,44:02"))


def test_specificities_parse_sorted_and_refuse_unknown_or_repeated() -> None:
    assert parse_specificities("b44, A2") == ("A2", "B44")
    assert parse_specificities("") == ()
    refused("unknown_hla_specificity", lambda: parse_specificities("A99"))
    refused("unknown_hla_specificity", lambda: parse_specificities("DR4"))
    refused("duplicate_hla_specificity", lambda: parse_specificities("A2,A2"))


def test_pra_is_exact_and_sensitisation_boundaries_hold() -> None:
    checked = validate_antibody_panel(panel())
    assert checked.specificities == ("A2", "B44")
    assert checked.pra_percent == Fraction(50)
    assert checked.sensitisation is Sensitisation.SENSITISED
    third = validate_antibody_panel(panel(panel_reactive=1, panel_total=3))
    assert third.pra_percent == Fraction(100, 3)
    boundary = validate_antibody_panel(panel(panel_reactive=72, panel_total=90))
    assert boundary.pra_percent == Fraction(80)
    assert boundary.sensitisation is Sensitisation.HIGHLY_SENSITISED
    below = validate_antibody_panel(panel(panel_reactive=71, panel_total=90))
    assert below.sensitisation is Sensitisation.SENSITISED
    clear = validate_antibody_panel(panel(specificities=(), panel_reactive=0))
    assert clear.pra_percent == Fraction(0)
    assert clear.sensitisation is Sensitisation.UNSENSITISED


def test_inconsistent_panels_are_refused() -> None:
    refused("implausible_panel_total", lambda: validate_antibody_panel(panel(panel_total=0)))
    refused("implausible_panel_reactive",
            lambda: validate_antibody_panel(panel(panel_reactive=91)))
    refused("specificity_without_reactivity",
            lambda: validate_antibody_panel(panel(panel_reactive=0)))
    refused("reactivity_without_specificity",
            lambda: validate_antibody_panel(panel(specificities=())))


def test_antibody_against_own_antigen_is_refused() -> None:
    typing = parse_platelet_typing("02:01,03:01", "07:02,44:02")
    refused("antibody_against_self",
            lambda: check_specificities_not_self(typing, validate_antibody_panel(panel())))
    other = validate_antibody_panel(panel(specificities=("A11", "B35")))
    check_specificities_not_self(typing, other)
