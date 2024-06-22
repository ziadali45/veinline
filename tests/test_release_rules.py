"""Release rules and lookback window selection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import raises_code
from veinline.release_rules import (
    PriorDonation,
    ReleaseEvaluation,
    evaluate_release,
    lookback_window_start,
    select_lookback_priors,
)
from veinline.test_algorithm import Interpretation, InterpretationStatus
from veinline.testing import REQUIRED_PANEL, TestCode

S = InterpretationStatus


def _evaluate(
    overrides: dict[TestCode, InterpretationStatus] | None = None,
    *,
    status: str = "quarantined",
    malaria_flagged: bool = False,
    extra: dict[TestCode, Interpretation] | None = None,
) -> ReleaseEvaluation:
    states = dict.fromkeys(REQUIRED_PANEL, S.CONFIRMED_NEGATIVE)
    states.update(overrides or {})
    interpretations = {code: Interpretation(code, state) for code, state in states.items()}
    interpretations.update(extra or {})
    return evaluate_release(
        donation_status=status,
        donation_type="whole_blood",
        interpretations=interpretations,
        malaria_flagged=malaria_flagged,
    )


GROUPING = TestCode.ABO_RH_CONFIRMATION
ANTIBODY = TestCode.ANTIBODY_SCREEN
HIV = TestCode.HIV_NAT


def test_release_all_negative_is_releasable() -> None:
    evaluation = _evaluate()
    assert evaluation.releasable is True
    assert evaluation.blocking == ()
    assert evaluation.must_discard is False
    assert evaluation.resolved == REQUIRED_PANEL


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (S.NOT_STARTED, "test_missing"),
        (S.INVALID_REPEAT_REQUIRED, "test_invalid_repeat_required"),
        (S.PENDING_REPEAT, "test_pending_repeat"),
        (S.PENDING_CONFIRMATORY, "test_pending_confirmatory"),
        (S.CONFIRMED_POSITIVE, "test_confirmed_positive"),
    ],
)
def test_release_blocking_codes_per_status(status: InterpretationStatus, code: str) -> None:
    evaluation = _evaluate({HIV: status})
    assert evaluation.releasable is False
    assert evaluation.blocking_codes == (code,)
    assert evaluation.blocking[0].test_code is HIV
    assert evaluation.must_discard is (code == "test_confirmed_positive")


def test_release_grouping_and_antibody_blocking() -> None:
    discrepancy = _evaluate({GROUPING: S.UNRESOLVED_DISCREPANCY})
    assert discrepancy.blocking_codes == ("grouping_discrepancy",)
    pending = _evaluate({ANTIBODY: S.ANTIBODY_IDENTIFICATION_PENDING})
    assert pending.blocking_codes == ("antibody_identification_pending",)
    identified = _evaluate({ANTIBODY: S.CONFIRMED_POSITIVE})  # identified antibody: no block
    assert identified.releasable is True
    assert identified.must_discard is False


def test_release_missing_tests_and_finished_donations() -> None:
    empty = evaluate_release(
        donation_status="collected", donation_type="double_red_cells", interpretations={}
    )
    assert empty.blocking_codes == ("test_missing",) * 9
    assert _evaluate(status="released").blocking_codes == ("already_released",)
    discarded = _evaluate(status="discarded")
    assert discarded.blocking_codes == ("donation_discarded",)
    assert discarded.must_discard is True
    with raises_code("unknown_donation_status"):
        _evaluate(status="issued")


def test_release_optional_malaria_rules() -> None:
    assert _evaluate().releasable is True  # absent optional test ignored
    malaria = TestCode.MALARIA_ANTIBODY
    blocked = _evaluate(extra={malaria: Interpretation(malaria, S.PENDING_REPEAT)})
    assert blocked.blocking_codes == ("test_pending_repeat",)
    assert blocked.blocking[0].test_code is malaria
    flagged = _evaluate(malaria_flagged=True)
    assert flagged.blocking_codes == ("test_missing",)
    assert flagged.required[-1] is malaria


TRIGGER = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)


def _prior(days_before: int, status: str = "released", marker: S | None = None) -> PriorDonation:
    return PriorDonation(
        donation_id=f"P-{days_before}-{status}",
        collected_at=TRIGGER - timedelta(days=days_before),
        status=status,
        marker_status=marker,
    )


def _selected(priors: list[PriorDonation], last_negative: datetime | None = None) -> list[str]:
    chosen = select_lookback_priors(
        priors, trigger_collected_at=TRIGGER, last_confirmed_negative_at=last_negative
    )
    return [p.donation_id for p in chosen]


def test_lookback_window_boundaries() -> None:
    priors = [_prior(366), _prior(365), _prior(1), _prior(0), _prior(-1)]
    assert _selected(priors) == ["P-365-released", "P-1-released"]


def test_lookback_stops_at_last_confirmed_negative() -> None:
    last_negative = TRIGGER - timedelta(days=90)
    priors = [_prior(120), _prior(90), _prior(89), _prior(10)]
    assert _selected(priors, last_negative) == ["P-89-released", "P-10-released"]
    assert lookback_window_start(TRIGGER, last_negative) == last_negative
    ancient = TRIGGER - timedelta(days=800)
    assert lookback_window_start(TRIGGER, ancient) == TRIGGER - timedelta(days=365)
    assert lookback_window_start(TRIGGER, None) == TRIGGER - timedelta(days=365)


def test_lookback_exclusions_and_priority_order() -> None:
    priors = [
        _prior(30, "quarantined"),
        _prior(60, "released"),
        _prior(20, "discarded"),
        _prior(40, "released", S.CONFIRMED_POSITIVE),
        _prior(10, "collected"),
        _prior(90, "released"),
    ]
    assert _selected(priors) == [
        "P-90-released",
        "P-60-released",
        "P-30-quarantined",
        "P-10-collected",
    ]
    chosen = select_lookback_priors(
        priors, trigger_collected_at=TRIGGER, last_confirmed_negative_at=None
    )
    assert [p.priority for p in chosen] == ["high", "high", "standard", "standard"]
