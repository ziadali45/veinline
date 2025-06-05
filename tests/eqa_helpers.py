"""Factories for EQA tests.

The default sample is assigned 100 with SD 5, so a participant value
of 100 + 5z sits at exactly z standard deviations and performance
sequences can be spelled in z units without arithmetic noise.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from veinline import eqa

REPORTED_AT = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def make_scheme(scheme_id: str = "EQA-1", **overrides: object) -> eqa.EqaScheme:
    scheme = eqa.EqaScheme(scheme_id, "Blood grouping EQA", "NEQAS",
                       eqa.EqaDiscipline.BLOOD_GROUPING, 6, date(2026, 1, 15))
    return replace(scheme, **overrides)  # type: ignore[arg-type]



def make_distribution(distribution_id: str = "DIST-1",
                      **overrides: object) -> eqa.EqaDistribution:
    distribution = eqa.EqaDistribution(distribution_id, "EQA-1", "2026/11",
                                   date(2026, 12, 1), date(2026, 12, 20))
    return replace(distribution, **overrides)  # type: ignore[arg-type]



def make_sample(sample_id: str = "SMP-1", **overrides: object) -> eqa.EqaSample:
    sample = eqa.EqaSample(sample_id, "DIST-1", "haemoglobin", "g/L",
                       Decimal("100"), Decimal("5"))
    return replace(sample, **overrides)  # type: ignore[arg-type]



def value_at_z(z: str) -> Decimal:
    """Participant value at exactly ``z`` SDs from the assigned 100."""
    return Decimal("100") + Decimal("5") * Decimal(z)


def make_result(result_id: str = "RES-1", *, z: str = "0",
                **overrides: object) -> eqa.ParticipantResult:
    result = eqa.ParticipantResult(result_id, "DIST-1", "SMP-1", "LAB-1",
                               value_at_z(z), "analyser-x", REPORTED_AT, "tech-1")
    return replace(result, **overrides)  # type: ignore[arg-type]



def scored_at_z(index: int, z: str, *, analyte: str = "haemoglobin") -> eqa.ScoredResult:
    """The index-th scored result at exact z, one day apart."""
    sample = make_sample(f"SMP-{index}", analyte=analyte)
    result = make_result(f"RES-{index}", z=z, sample_id=sample.sample_id,
                         reported_at=REPORTED_AT + timedelta(days=index))
    scored = eqa.score_result(result, sample)
    assert scored is not None
    return scored


def blind_sample(sample_id: str = "SMP-1", **overrides: object) -> eqa.EqaSample:
    """A sample as issued: assigned value/SD not yet revealed."""
    return make_sample(sample_id, assigned_value=None, assigned_sd=None, **overrides)
