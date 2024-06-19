"""Per-test result algorithm: interpretation and allowed next steps.

Invalid results never count towards a stage; they stay in the history
for traceability and the stage is performed again. Grouping resolves
only through a concordant repeat, screening tests through the
duplicate-repeat then confirmatory path in ``veinline.testing``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from veinline.blood import BloodGroup
from veinline.errors import ValidationError
from veinline.testing import REPEAT_DUPLICATE_COUNT, Result, Stage, TestCategory, TestCode


class InterpretationStatus(Enum):
    NOT_STARTED = "not_started"
    PENDING_REPEAT = "pending_repeat"
    PENDING_CONFIRMATORY = "pending_confirmatory"
    CONFIRMED_NEGATIVE = "confirmed_negative"
    CONFIRMED_POSITIVE = "confirmed_positive"
    UNRESOLVED_DISCREPANCY = "unresolved_discrepancy"
    INVALID_REPEAT_REQUIRED = "invalid_repeat_required"
    ANTIBODY_IDENTIFICATION_PENDING = "antibody_identification_pending"


_Status = InterpretationStatus


@dataclass(frozen=True)
class RecordedResult:
    """One result in a test's history, in the order it was recorded."""

    stage: Stage
    result: Result
    confirmed_group: BloodGroup | None = None
    detail: str = ""


@dataclass(frozen=True)
class Interpretation:
    test_code: TestCode
    status: _Status
    next_stages: tuple[Stage, ...] = ()
    valid_results: int = 0
    invalid_results: int = 0
    repeat_results: int = 0
    confirmed_group: BloodGroup | None = None
    specificity: str = ""

    @property
    def is_terminal(self) -> bool:
        return not self.next_stages


_NEXT_STAGES: dict[_Status, tuple[Stage, ...]] = {
    _Status.NOT_STARTED: (Stage.INITIAL,),
    _Status.INVALID_REPEAT_REQUIRED: (Stage.INITIAL,),
    _Status.PENDING_REPEAT: (Stage.REPEAT,),
    _Status.UNRESOLVED_DISCREPANCY: (Stage.REPEAT,),
    _Status.PENDING_CONFIRMATORY: (Stage.CONFIRMATORY,),
    _Status.ANTIBODY_IDENTIFICATION_PENDING: (Stage.CONFIRMATORY,),
}


def _sequence_error(test_code: TestCode, entry: RecordedResult, status: _Status) -> None:
    message = f"{entry.stage.value} result cannot follow {status.value} for {test_code.value}"
    raise ValidationError(message, code="invalid_result_sequence")


def _grouping_status(valid: list[RecordedResult]) -> _Status:
    if not valid:
        return _Status.NOT_STARTED
    if valid[-1].result is Result.NEGATIVE:
        return _Status.CONFIRMED_NEGATIVE
    # Reactive and indeterminate grouping both leave the group
    # unresolved; only a concordant repeat clears the discrepancy.
    return _Status.UNRESOLVED_DISCREPANCY


def _screening_status(test_code: TestCode, valid: list[RecordedResult]) -> _Status:
    status = _Status.NOT_STARTED
    if valid and valid[0].result is Result.NEGATIVE:
        status = _Status.CONFIRMED_NEGATIVE
    elif valid:
        repeats = [e for e in valid[1:] if e.stage is Stage.REPEAT]
        decisive = [
            e
            for e in valid
            if e.stage is Stage.CONFIRMATORY and e.result is not Result.INDETERMINATE
        ]
        if len(repeats) < REPEAT_DUPLICATE_COUNT:
            status = _Status.PENDING_REPEAT
        elif all(e.result is Result.NEGATIVE for e in repeats):
            status = _Status.CONFIRMED_NEGATIVE
        elif not decisive:
            status = _Status.PENDING_CONFIRMATORY
        elif decisive[-1].result is Result.NEGATIVE:
            status = _Status.CONFIRMED_NEGATIVE
        elif test_code is TestCode.ANTIBODY_SCREEN and not decisive[-1].detail.strip():
            # A confirmed antibody without a specificity is not usable
            # information: identification must precede release.
            status = _Status.ANTIBODY_IDENTIFICATION_PENDING
        else:
            status = _Status.CONFIRMED_POSITIVE
    return status


def _check_sequence(test_code: TestCode, history: tuple[RecordedResult, ...]) -> _Status:
    """Replay a history, refusing any step the algorithm forbids.

    Stored histories are built through ``validate_next``; this guards
    imported or hand-edited rows from being read as a legitimate path.
    """
    valid: list[RecordedResult] = []
    status = _Status.NOT_STARTED
    for entry in history:
        if entry.stage not in _NEXT_STAGES.get(status, ()):
            _sequence_error(test_code, entry, status)
        if entry.result is Result.INVALID:
            if not valid:
                status = _Status.INVALID_REPEAT_REQUIRED
            continue
        if (
            status is _Status.ANTIBODY_IDENTIFICATION_PENDING
            and entry.result is not Result.REACTIVE
        ):
            _sequence_error(test_code, entry, status)
        valid.append(entry)
        grouping = test_code.category is TestCategory.GROUPING
        status = _grouping_status(valid) if grouping else _screening_status(test_code, valid)
    return status


def interpret_test(test_code: TestCode, history: tuple[RecordedResult, ...]) -> Interpretation:
    """Current interpretation of one test from its recorded results."""
    status = _check_sequence(test_code, history)
    valid = [e for e in history if e.result is not Result.INVALID]
    confirmatory = [e for e in valid if e.stage is Stage.CONFIRMATORY]
    specificity = ""
    if test_code is TestCode.ANTIBODY_SCREEN and confirmatory:
        specificity = confirmatory[-1].detail.strip()
    grouping = test_code.category is TestCategory.GROUPING
    return Interpretation(
        test_code,
        status,
        _NEXT_STAGES.get(status, ()),
        len(valid),
        len(history) - len(valid),
        sum(1 for e in valid if e.stage is Stage.REPEAT),
        valid[-1].confirmed_group if grouping and valid else None,
        specificity,
    )


def validate_next(
    test_code: TestCode,
    history: tuple[RecordedResult, ...],
    stage: Stage,
    result: Result,
    *,
    confirmed_group: BloodGroup | None = None,
    detail: str = "",
    labelled_group: BloodGroup | None = None,
) -> Interpretation:
    """Refuse a result the algorithm does not allow next.

    Returns the interpretation once the result is recorded, so callers
    can plan side effects before writing.
    """
    current = interpret_test(test_code, history)
    if stage not in current.next_stages:
        allowed = ", ".join(s.value for s in current.next_stages) or "none (test complete)"
        message = (
            f"cannot record {stage.value} for {test_code.value} while it is "
            f"{current.status.value}; allowed stage: {allowed}"
        )
        raise ValidationError(message, code="invalid_result_sequence")
    _validate_fields(
        test_code,
        status=current.status,
        stage=stage,
        result=result,
        group=confirmed_group,
        detail=detail,
        labelled=labelled_group,
    )
    return interpret_test(
        test_code, (*history, RecordedResult(stage, result, confirmed_group, detail))
    )


def _validate_fields(
    code: TestCode,
    *,
    status: _Status,
    stage: Stage,
    result: Result,
    group: BloodGroup | None,
    detail: str,
    labelled: BloodGroup | None,
) -> None:
    if code.category is TestCategory.GROUPING:
        _validate_grouping(result, group, labelled)
    elif group is not None:
        message = "confirmed_group is only recorded for abo_rh_confirmation"
        raise ValidationError(message, code="unexpected_confirmed_group")
    if code is not TestCode.ANTIBODY_SCREEN:
        return
    pending_id = status is _Status.ANTIBODY_IDENTIFICATION_PENDING
    if pending_id and (result is not Result.REACTIVE or not detail.strip()):
        message = "antibody identification requires reactive confirmatory result with specificity"
        raise ValidationError(message, code="antibody_identification_required")
    reactive_confirmatory = stage is Stage.CONFIRMATORY and result is Result.REACTIVE
    if not pending_id and reactive_confirmatory and not detail.strip():
        message = "reactive antibody confirmatory result requires specificity in detail"
        raise ValidationError(message, code="antibody_specificity_required")


def _validate_grouping(
    result: Result, group: BloodGroup | None, labelled: BloodGroup | None
) -> None:
    if group is None:
        message = "abo_rh_confirmation requires the laboratory confirmed_group"
        raise ValidationError(message, code="confirmed_group_required")
    if labelled is None or result is Result.INVALID:
        return
    # Negative means concordant and reactive means discrepant; a row
    # claiming one while carrying the other group is a recording error.
    # Indeterminate may carry either provisional reading.
    inconsistent = (result is Result.NEGATIVE and group is not labelled) or (
        result is Result.REACTIVE and group is labelled
    )
    if inconsistent:
        message = (
            f"grouping result {result.value} inconsistent with confirmed group "
            f"{group.value} against labelled {labelled.value}"
        )
        raise ValidationError(message, code="grouping_result_inconsistent")
