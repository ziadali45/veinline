"""Factories for custody tests, shared by store and CLI suites."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from veinline.custody import Container, CustodyTransfer, LabSample, SampleType

COLLECTED = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def at(hours: float = 0, minutes: int = 0) -> datetime:
    return COLLECTED + timedelta(hours=hours, minutes=minutes)


def make_sample(sample_id: str = "SMP-1", **overrides: object) -> LabSample:
    values: dict[str, object] = {
        "sample_id": sample_id, "sample_type": SampleType.EDTA_WHOLE_BLOOD,
        "source_ref": "DON-1", "collected_at": COLLECTED, "collected_by": "ward-1",
        "container": Container.EDTA_TUBE, "volume_ml": Decimal("4.5")}
    values.update(overrides)
    return LabSample(**values)  # type: ignore[arg-type]


def make_transfer(transfer_id: str = "TR-1", **overrides: object) -> CustodyTransfer:
    values: dict[str, object] = {
        "transfer_id": transfer_id, "sample_id": "SMP-1", "from_holder": "ward-1",
        "to_holder": "courier-1", "dispatched_at": at(1)}
    values.update(overrides)
    return CustodyTransfer(**values)  # type: ignore[arg-type]
