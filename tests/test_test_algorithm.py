"""Result algorithm: screening, grouping, antibody identification.

Histories are compact ``stage:result`` tokens (i/r/c for
initial/repeat/confirmatory, neg/rea/ind/inv for results; grouping
adds ``:group``), so each table row is one readable line.
"""

from __future__ import annotations

import pytest

from conftest import refused
from veinline.blood import BloodGroup
from veinline.test_algorithm import (
    Interpretation,
    InterpretationStatus,
    RecordedResult,
    interpret_test,
    validate_next,
)
from veinline.testing import Result, Stage, TestCode

S = InterpretationStatus


_STAGES = {"i": Stage.INITIAL, "r": Stage.REPEAT, "c": Stage.CONFIRMATORY}
_RESULTS = {"neg": Result.NEGATIVE, "rea": Result.REACTIVE, "ind": Result.INDETERMINATE,
            "inv": Result.INVALID}


def history(spec: str) -> tuple[RecordedResult, ...]:
    entries = []
    for token in spec.split():
        parts = token.split(":")
        group = BloodGroup.parse(parts[2]) if len(parts) > 2 else None
        entries.append(RecordedResult(_STAGES[parts[0]], _RESULTS[parts[1]], group))
    return tuple(entries)


ALGORITHM_CASES = [
    ("", S.NOT_STARTED, (Stage.INITIAL,)),
    ("i:inv", S.INVALID_REPEAT_REQUIRED, (Stage.INITIAL,)),
    ("i:neg", S.CONFIRMED_NEGATIVE, ()),
    ("i:rea", S.PENDING_REPEAT, (Stage.REPEAT,)),
    ("i:ind", S.PENDING_REPEAT, (Stage.REPEAT,)),
    ("i:rea r:neg", S.PENDING_REPEAT, (Stage.REPEAT,)),
    ("i:rea r:neg r:neg", S.CONFIRMED_NEGATIVE, ()),
    ("i:ind r:neg r:neg", S.CONFIRMED_NEGATIVE, ()),
    ("i:rea r:rea r:neg", S.PENDING_CONFIRMATORY, (Stage.CONFIRMATORY,)),
    ("i:ind r:ind r:neg", S.PENDING_CONFIRMATORY, (Stage.CONFIRMATORY,)),
    ("i:rea r:rea r:rea c:neg", S.CONFIRMED_NEGATIVE, ()),
    ("i:rea r:neg r:rea c:rea", S.CONFIRMED_POSITIVE, ()),
    ("i:rea r:rea r:neg c:ind", S.PENDING_CONFIRMATORY, (Stage.CONFIRMATORY,)),
    ("i:rea r:rea r:neg c:inv c:neg", S.CONFIRMED_NEGATIVE, ()),
    ("i:inv i:rea r:inv", S.PENDING_REPEAT, (Stage.REPEAT,)),
]


@pytest.mark.parametrize(("spec", "status", "next_stages"), ALGORITHM_CASES)
def test_screening_algorithm_table(
    spec: str, status: InterpretationStatus, next_stages: tuple[Stage, ...]
) -> None:
    interpretation = interpret_test(TestCode.HIV_NAT, history(spec))
    assert interpretation.status is status
    assert interpretation.next_stages == next_stages
    assert interpretation.is_terminal is (not next_stages)


def next_result(code: TestCode, entries: tuple[RecordedResult, ...], stage: Stage,
                result: Result, *, group: BloodGroup | None = None, detail: str = "",
                labelled: BloodGroup | None = None) -> Interpretation:
    entry = RecordedResult(stage, result, group, detail)
    return validate_next(code, entries, entry, labelled_group=labelled)


def test_interpretation_counts_valid_invalid_and_repeats() -> None:
    spec = "i:inv i:rea r:inv r:neg"
    interpretation = interpret_test(TestCode.HIV_NAT, history(spec))
    assert interpretation.valid_results == 2
    assert interpretation.invalid_results == 2
    assert interpretation.repeat_results == 1


GROUPING_CASES = [
    ("i:neg:O-", S.CONFIRMED_NEGATIVE, (), BloodGroup.O_NEG),
    ("i:rea:A+", S.UNRESOLVED_DISCREPANCY, (Stage.REPEAT,), BloodGroup.A_POS),
    ("i:ind:O-", S.UNRESOLVED_DISCREPANCY, (Stage.REPEAT,), BloodGroup.O_NEG),
    ("i:rea:A+ r:neg:O-", S.CONFIRMED_NEGATIVE, (), BloodGroup.O_NEG),
    ("i:rea:A+ r:rea:A+ r:ind:O-", S.UNRESOLVED_DISCREPANCY, (Stage.REPEAT,), BloodGroup.O_NEG),
    ("i:inv:O-", S.INVALID_REPEAT_REQUIRED, (Stage.INITIAL,), None),
]


@pytest.mark.parametrize(("spec", "status", "next_stages", "group"), GROUPING_CASES)
def test_grouping_algorithm_table(spec: str, status: InterpretationStatus,
                                  next_stages: tuple[Stage, ...],
                                  group: BloodGroup | None) -> None:
    interpretation = interpret_test(TestCode.ABO_RH_CONFIRMATION, history(spec))
    assert interpretation.status is status
    assert interpretation.next_stages == next_stages
    assert interpretation.confirmed_group is group


def test_antibody_identification_pending_and_resolution() -> None:
    pending = history("i:rea r:rea r:neg c:rea")
    interpretation = interpret_test(TestCode.ANTIBODY_SCREEN, pending)
    assert interpretation.status is S.ANTIBODY_IDENTIFICATION_PENDING
    assert interpretation.next_stages == (Stage.CONFIRMATORY,)
    resolved = next_result(TestCode.ANTIBODY_SCREEN, pending, Stage.CONFIRMATORY,
                           Result.REACTIVE, detail="anti-K")
    assert resolved.status is S.CONFIRMED_POSITIVE
    assert resolved.specificity == "anti-K"
    refused("antibody_identification_required", lambda: next_result(
        TestCode.ANTIBODY_SCREEN, pending, Stage.CONFIRMATORY, Result.NEGATIVE))
    refused("antibody_identification_required", lambda: next_result(
        TestCode.ANTIBODY_SCREEN, pending, Stage.CONFIRMATORY, Result.REACTIVE, detail="  "))


@pytest.mark.parametrize("spec", ["r:neg", "c:neg", "i:neg i:neg", "i:neg r:neg", "i:rea c:rea",
                                  "i:rea r:neg r:neg c:neg", "i:rea r:rea r:neg r:neg"])
def test_impossible_histories_are_refused(spec: str) -> None:
    refused("invalid_result_sequence", lambda: interpret_test(TestCode.HIV_NAT, history(spec)))


def test_validate_next_stage_and_field_rules() -> None:
    refused("invalid_result_sequence",
            lambda: next_result(TestCode.HIV_NAT, (), Stage.REPEAT, Result.NEGATIVE))
    refused("unexpected_confirmed_group", lambda: next_result(
        TestCode.HIV_NAT, (), Stage.INITIAL, Result.NEGATIVE, group=BloodGroup.O_NEG))
    refused("confirmed_group_required", lambda: next_result(
        TestCode.ABO_RH_CONFIRMATION, (), Stage.INITIAL, Result.NEGATIVE))
    for result, group in [(Result.NEGATIVE, BloodGroup.A_POS), (Result.REACTIVE, BloodGroup.O_NEG)]:
        refused("grouping_result_inconsistent", lambda result=result, group=group: next_result(
            TestCode.ABO_RH_CONFIRMATION, (), Stage.INITIAL, result, group=group,
            labelled=BloodGroup.O_NEG))
    # Indeterminate grouping may carry either provisional reading.
    provisional = next_result(TestCode.ABO_RH_CONFIRMATION, (), Stage.INITIAL,
                              Result.INDETERMINATE, group=BloodGroup.O_NEG,
                              labelled=BloodGroup.O_NEG)
    assert provisional.status is S.UNRESOLVED_DISCREPANCY


def test_antibody_confirmatory_reactive_requires_specificity() -> None:
    entries = history("i:rea r:rea r:neg")
    refused("antibody_specificity_required", lambda: next_result(
        TestCode.ANTIBODY_SCREEN, entries, Stage.CONFIRMATORY, Result.REACTIVE))
    identified = next_result(TestCode.ANTIBODY_SCREEN, entries, Stage.CONFIRMATORY,
                             Result.REACTIVE, detail="anti-D")
    assert identified.specificity == "anti-D"


def test_grouping_not_started_and_unlabelled_results() -> None:
    empty = interpret_test(TestCode.ABO_RH_CONFIRMATION, ())
    assert empty.status is S.NOT_STARTED
    assert empty.next_stages == (Stage.INITIAL,)
    assert empty.confirmed_group is None
    unlabelled = next_result(TestCode.ABO_RH_CONFIRMATION, (), Stage.INITIAL,
                             Result.NEGATIVE, group=BloodGroup.A_POS)
    assert unlabelled.status is S.CONFIRMED_NEGATIVE
    assert unlabelled.confirmed_group is BloodGroup.A_POS
    invalid = next_result(TestCode.ABO_RH_CONFIRMATION, (), Stage.INITIAL,
                          Result.INVALID, group=BloodGroup.A_POS, labelled=BloodGroup.O_NEG)
    assert invalid.status is S.INVALID_REPEAT_REQUIRED
    assert invalid.invalid_results == 1


def test_antibody_pending_history_cannot_turn_negative() -> None:
    pending_then_negative = history("i:rea r:rea r:neg c:rea c:neg")
    refused("invalid_result_sequence",
            lambda: interpret_test(TestCode.ANTIBODY_SCREEN, pending_then_negative))
