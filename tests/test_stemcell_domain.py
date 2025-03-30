"""Cord unit domain: closed HLA panel, unit validation, match, dose."""

from __future__ import annotations

import pytest

from conftest import refused
from stemcell_helpers import RECIPIENT_HLA
from veinline.stemcell import HlaTyping, parse_hla_pair, parse_hla_typing, validate_hla


def test_hla_typing_normalises_spellings_and_order() -> None:
    typing = parse_hla_typing("03:01,02:01", "B*44:02/B*07:02", "DR*15:01,DRB1*04:01")
    assert typing == RECIPIENT_HLA
    assert typing.describe() == "A A*02:01/A*03:01 B B*07:02/B*44:02 DRB1 DRB1*04:01/DRB1*15:01"
    assert [locus for locus, _ in typing.loci()] == ["A", "B", "DR"]


def test_hla_homozygosity_is_a_real_typing() -> None:
    typing = validate_hla(HlaTyping(a=("02:01", "A*02:01"), b=("08:01", "08:01"),
                                    dr=("03:01", "03:01")))
    assert typing.a == ("A*02:01", "A*02:01") and typing.dr == ("DRB1*03:01", "DRB1*03:01")


@pytest.mark.parametrize(("a", "b", "dr", "code"), [
    ("99:99,02:01", "07:02,44:02", "04:01,15:01", "unknown_hla_allele"),
    ("02:01,03:01", "07:02,99:01", "04:01,15:01", "unknown_hla_allele"),
    ("02:01,03:01", "07:02,44:02", "04:01,99:01", "unknown_hla_allele"),
    ("B*07:02,03:01", "07:02,44:02", "04:01,15:01", "hla_locus_mismatch"),
    ("02:01,03:01", "A*02:01,44:02", "04:01,15:01", "hla_locus_mismatch"),
    ("02:01", "07:02,44:02", "04:01,15:01", "malformed_hla_typing"),
    ("02:01,03:01,11:01", "07:02,44:02", "04:01,15:01", "malformed_hla_typing"),
    ("", "07:02,44:02", "04:01,15:01", "malformed_hla_typing"),
])
def test_hla_panel_is_closed(a: str, b: str, dr: str, code: str) -> None:
    refused(code, lambda: parse_hla_typing(a, b, dr))


def test_parse_hla_pair_trims_and_splits() -> None:
    assert parse_hla_pair(" 02:01 / 03:01 ", "A") == ("02:01", "03:01")
