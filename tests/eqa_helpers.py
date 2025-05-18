"""Factories for EQA tests.

The default sample is assigned 100 with SD 5, so a participant value
of 100 + 5z sits at exactly z standard deviations and performance
sequences can be spelled in z units without arithmetic noise.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from veinline.eqa import (
    DistributionStatus,
    EqaDiscipline,
    EqaDistribution,
    EqaSample,
    EqaScheme,
    ParticipantResult,
    ScoredResult,
    score_result,
)

REPORTED_AT = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def make_scheme(scheme_id: str = "EQA-1", **overrides: object) -> EqaScheme:
    values: dict[str, object] = {
        "scheme_id": scheme_id, "name": "Blood grouping EQA", "provider": "NEQAS",
        "discipline": EqaDiscipline.BLOOD_GROUPING, "distributions_per_year": 6,
        "enrolled_on": date(2026, 1, 15)}
    values.update(overrides)
    return EqaScheme(**values)  # type: ignore[arg-type]


def make_distribution(distribution_id: str = "DIST-1", **overrides: object) -> EqaDistribution:
    values: dict[str, object] = {
        "distribution_id": distribution_id, "scheme_id": "EQA-1", "reference": "2026/11",
        "issued_on": date(2026, 12, 1), "closes_on": date(2026, 12, 20),
        "status": DistributionStatus.PLANNED}
    values.update(overrides)
    return EqaDistribution(**values)  # type: ignore[arg-type]


def make_sample(sample_id: str = "SMP-1", **overrides: object) -> EqaSample:
    values: dict[str, object] = {
        "sample_id": sample_id, "distribution_id": "DIST-1", "analyte": "haemoglobin",
        "unit": "g/L", "assigned_value": Decimal("100"), "assigned_sd": Decimal("5")}
    values.update(overrides)
    return EqaSample(**values)  # type: ignore[arg-type]


def value_at_z(z: str) -> Decimal:
    """Participant value at exactly ``z`` SDs from the assigned 100."""
    return Decimal("100") + Decimal("5") * Decimal(z)


def make_result(result_id: str = "RES-1", *, z: str = "0",
                **overrides: object) -> ParticipantResult:
    values: dict[str, object] = {
        "result_id": result_id, "distribution_id": "DIST-1", "sample_id": "SMP-1",
        "participant_id": "LAB-1", "value": value_at_z(z), "method": "analyser-x",
        "reported_at": REPORTED_AT, "reported_by": "tech-1"}
    values.update(overrides)
    return ParticipantResult(**values)  # type: ignore[arg-type]


def scored_at_z(index: int, z: str, *, analyte: str = "haemoglobin") -> ScoredResult:
    """The index-th scored result at exact z, one day apart."""
    sample = make_sample(f"SMP-{index}", analyte=analyte)
    result = make_result(f"RES-{index}", z=z, sample_id=sample.sample_id,
                         reported_at=REPORTED_AT + timedelta(days=index))
    scored = score_result(result, sample)
    assert scored is not None
    return scored
