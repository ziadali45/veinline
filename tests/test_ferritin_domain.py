"""Ferritin classification boundaries are exact, per sex."""

from datetime import date
from fractions import Fraction

import pytest

from conftest import refused
from veinline.donors import Sex
from veinline.ferritin import (
    FerritinResult,
    IronStatus,
    classify_iron,
    parse_ferritin,
    thresholds_for,
    validate_result,
)

TODAY = date(2026, 12, 24)


@pytest.mark.parametrize(("sex", "value", "status"), [
    (Sex.FEMALE, "14.99", IronStatus.DEFICIENT), (Sex.FEMALE, "15", IronStatus.BORDERLINE),
    (Sex.FEMALE, "29.99", IronStatus.BORDERLINE), (Sex.FEMALE, "30", IronStatus.ADEQUATE),
    (Sex.FEMALE, "150", IronStatus.ADEQUATE), (Sex.FEMALE, "150.01", IronStatus.HIGH),
    (Sex.MALE, "14.99", IronStatus.DEFICIENT), (Sex.MALE, "15", IronStatus.BORDERLINE),
    (Sex.MALE, "49.99", IronStatus.BORDERLINE), (Sex.MALE, "50", IronStatus.ADEQUATE),
    (Sex.MALE, "300", IronStatus.ADEQUATE), (Sex.MALE, "300.01", IronStatus.HIGH),
    # Unspecified takes the wider borderline band, lower high line.
    (Sex.UNSPECIFIED, "49.99", IronStatus.BORDERLINE),
    (Sex.UNSPECIFIED, "50", IronStatus.ADEQUATE),
    (Sex.UNSPECIFIED, "150.01", IronStatus.HIGH),
    # The same value reads differently by sex: 40 is adequate for a
    # female donor, still borderline for a male donor.
    (Sex.FEMALE, "40", IronStatus.ADEQUATE), (Sex.MALE, "40", IronStatus.BORDERLINE),
])
def test_classification_boundaries(sex: Sex, value: str, status: IronStatus) -> None:
    assert classify_iron(Fraction(value), sex) is status


def test_thresholds_and_at_risk() -> None:
    assert thresholds_for(Sex.MALE).adequate_from == Fraction(50)
    assert IronStatus.DEFICIENT.at_risk and IronStatus.BORDERLINE.at_risk
    assert not IronStatus.ADEQUATE.at_risk and not IronStatus.HIGH.at_risk


def test_parse_ferritin_is_exact() -> None:
    assert parse_ferritin("12.5") == Fraction(25, 2)
    assert parse_ferritin(" 30 ") == Fraction(30)
    for bad, code in [("abc", "bad_ferritin"), ("0", "implausible_ferritin"),
                      ("-3", "implausible_ferritin"), ("2000.01", "implausible_ferritin")]:
        refused(code, lambda bad=bad: parse_ferritin(bad))


def make_result(**overrides: object) -> FerritinResult:
    fields: dict[str, object] = {
        "result_id": "FER-1", "donor_id": "D-1", "ferritin_ng_ml": Fraction(25, 2),
        "assayed_on": date(2026, 12, 20), "assay": "immunoassay", "recorded_by": "nurse-1",
    }
    fields.update(overrides)
    return FerritinResult(**fields)  # type: ignore[arg-type]


def test_validate_result_normalises_and_refuses() -> None:
    stored = validate_result(make_result(assay=" immunoassay ", notes=" low "), today=TODAY)
    assert stored.assay == "immunoassay" and stored.notes == "low"
    assert stored.status(Sex.FEMALE) is IronStatus.DEFICIENT
    refused("future_assayed_on",
            lambda: validate_result(make_result(assayed_on=date(2026, 12, 25)), today=TODAY))
    refused("ferritin_not_exact",
            lambda: validate_result(make_result(ferritin_ng_ml=12.5), today=TODAY))
    refused("blank_assay", lambda: validate_result(make_result(assay=" "), today=TODAY))
