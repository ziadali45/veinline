"""Cord unit domain: closed HLA panel, unit validation, match, dose."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

import pytest

from conftest import NOW, refused
from stemcell_helpers import RECIPIENT_HLA, make_unit
from veinline.stemcell import (
    MIN_CD34_PER_KG,
    MIN_TNC_PER_KG,
    CordUnitStatus,
    DiscardReason,
    HlaTyping,
    ProcessingStatus,
    assess_unit,
    cell_dose,
    match_grade,
    parse_hla_pair,
    parse_hla_typing,
    rank_matches,
    require_min_matched,
    require_recipient_weight,
    validate_hla,
    validate_unit,
)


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


def test_validate_unit_normalises_and_reports_searchable() -> None:
    unit = validate_unit(make_unit(" CB-9 ", collection_site="  City Maternity ",
                                   hla_a_one="03:01", hla_a_two="A*02:01", notes=" ok "))
    assert unit.unit_id == "CB-9" and unit.hla == RECIPIENT_HLA and unit.notes == "ok"
    assert unit.searchable
    assert not validate_unit(make_unit(
        processing_status=ProcessingStatus.QUARANTINED, cryo_tank=None,
        cryo_position=None)).searchable
    assert require_recipient_weight(20.0) == 20.0


@pytest.mark.parametrize(("changes", "code"), [
    ({"unit_id": "bad id!"}, "invalid_unit_id"),
    ({"collection_site": "  "}, "blank_collection_site"),
    ({"collected_at": datetime(2026, 12, 24, 9, 30)}, "naive_datetime"),
    ({"volume_ml": 9}, "implausible_cord_volume"),
    ({"volume_ml": 301}, "implausible_cord_volume"),
    ({"total_nucleated_cells": 9_999_999}, "implausible_tnc"),
    ({"cd34_cells": 50_000_001}, "implausible_cd34"),
    ({"cd34_cells": 30_000_000, "total_nucleated_cells": 20_000_000}, "cd34_exceeds_tnc"),
    ({"hla_b_one": "B*99:99"}, "unknown_hla_allele"),
    ({"cryo_tank": None}, "cryostorage_missing"),
    ({"cryo_position": " "}, "blank_cryo_position"),
    ({"processing_status": ProcessingStatus.COLLECTED}, "cryostorage_unexpected"),
    ({"status": CordUnitStatus.RESERVED}, "reservation_incomplete"),
    ({"reserved_for": "R-1"}, "reservation_unexpected"),
    ({"status": CordUnitStatus.DISCARDED}, "discard_reason_missing"),
    ({"discard_reason": DiscardReason.CLOTTED}, "discard_reason_unexpected"),
])
def test_validate_unit_refuses(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_unit(make_unit(**changes)))


def test_reserved_and_discarded_states_validate_whole() -> None:
    reserved = validate_unit(make_unit(status=CordUnitStatus.RESERVED, reserved_for=" R-1 ",
                                       reserved_at=NOW))
    assert reserved.reserved_for == "R-1" and not reserved.searchable
    discarded = validate_unit(make_unit(status=CordUnitStatus.DISCARDED,
                                        discard_reason=DiscardReason.CONTAMINATION))
    assert discarded.discard_reason is DiscardReason.CONTAMINATION
    refused("naive_datetime", lambda: validate_unit(make_unit(
        status=CordUnitStatus.RESERVED, reserved_for="R-1",
        reserved_at=datetime(2026, 12, 24))))
    refused("implausible_recipient_weight", lambda: require_recipient_weight(1.9))
    refused("implausible_recipient_weight", lambda: require_recipient_weight(200.1))


def _typing(a: tuple[str, str], b: tuple[str, str], dr: tuple[str, str]) -> HlaTyping:
    return HlaTyping(a=a, b=b, dr=dr)


@pytest.mark.parametrize(("unit_hla", "matched", "label", "mismatched"), [
    (RECIPIENT_HLA, 6, "6/6", ()),
    (_typing(("A*02:01", "A*11:01"), RECIPIENT_HLA.b, RECIPIENT_HLA.dr),
     5, "5/6", ("A",)),
    (_typing(("A*02:01", "A*11:01"), ("B*07:02", "B*08:01"), RECIPIENT_HLA.dr),
     4, "4/6", ("A", "B")),
    (_typing(("A*11:01", "A*24:02"), ("B*08:01", "B*18:01"), RECIPIENT_HLA.dr),
     2, "2/6", ("A", "B")),
    (_typing(("A*11:01", "A*24:02"), ("B*08:01", "B*18:01"),
             ("DRB1*03:01", "DRB1*07:01")), 0, "0/6", ("A", "B", "DR")),
])
def test_match_grade_exact(unit_hla: HlaTyping, matched: int, label: str,
                           mismatched: tuple[str, ...]) -> None:
    grade = match_grade(unit_hla, RECIPIENT_HLA)
    assert grade.matched == matched and grade.label == label
    assert grade.mismatched_loci == mismatched
    assert grade.acceptable is (matched >= 4)
    assert sum(shared for _, shared in grade.by_locus) == matched


def test_match_grade_counts_multiplicity() -> None:
    homozygous = _typing(("A*02:01", "A*02:01"), RECIPIENT_HLA.b, RECIPIENT_HLA.dr)
    one_copy = _typing(("A*02:01", "A*11:01"), RECIPIENT_HLA.b, RECIPIENT_HLA.dr)
    # Recipient homozygous, unit one copy: 1 at A, not 2.
    assert match_grade(one_copy, homozygous).by_locus[0] == ("A", 1)
    assert match_grade(homozygous, homozygous).matched == 6
    # Unit homozygous, recipient heterozygous sharing one: also 1.
    assert match_grade(homozygous, RECIPIENT_HLA).by_locus[0] == ("A", 1)


def test_cell_dose_exact_boundary() -> None:
    at_floor = make_unit(total_nucleated_cells=500_000_000, cd34_cells=3_000_000)
    dose = cell_dose(at_floor, 20.0)
    assert dose.tnc_per_kg == MIN_TNC_PER_KG and dose.cd34_per_kg == MIN_CD34_PER_KG
    assert dose.adequate and dose.shortfalls == ()
    one_less = make_unit(total_nucleated_cells=499_999_999, cd34_cells=2_999_999)
    short = cell_dose(one_less, 20.0)
    assert short.tnc_per_kg == Fraction(499_999_999, 20)
    assert short.shortfalls == ("tnc_dose_below_minimum", "cd34_dose_below_minimum")
    assert not short.adequate
    # Decimal weight is exact: 12.5 kg needs 312,500,000 TNC at the floor.
    assert cell_dose(make_unit(total_nucleated_cells=312_500_000), 12.5).tnc_per_kg \
        == MIN_TNC_PER_KG


def test_assess_and_rank_matches() -> None:
    exact_low_dose = assess_unit(
        make_unit("CB-LOW", total_nucleated_cells=100_000_000), RECIPIENT_HLA, 20.0)
    four_of_six = assess_unit(make_unit(
        "CB-4", hla_a_two="A*11:01", hla_b_two="B*08:01"), RECIPIENT_HLA, 20.0)
    exact = assess_unit(make_unit("CB-6"), RECIPIENT_HLA, 20.0)
    assert exact.adequate and exact.refusal_codes == ()
    assert not exact_low_dose.adequate
    assert exact_low_dose.refusal_codes == ("tnc_dose_below_minimum",)
    assert four_of_six.adequate and four_of_six.grade.label == "4/6"
    strict = assess_unit(four_of_six.unit, RECIPIENT_HLA, 20.0, min_matched=5)
    assert strict.refusal_codes == ("hla_match_below_minimum",)
    ranked = rank_matches([exact_low_dose, four_of_six, exact])
    assert [match.unit.unit_id for match in ranked] == ["CB-6", "CB-4", "CB-LOW"]
    refused("invalid_min_match", lambda: require_min_matched(3))
    refused("invalid_min_match", lambda: require_min_matched(7))
    assert require_min_matched(4) == 4 and require_min_matched(6) == 6
