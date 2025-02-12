"""Factories for laboratory QC tests.

The default lot targets a mean of 100 with SD 5, so a measured
value of 100 + 5z sits at exactly z standard deviations and test
sequences can be spelled in z units without arithmetic noise.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from veinline.lab_qc import QcLevel, QcLot
from veinline.testing import TestCode

RUN_AT = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def make_qc_lot(lot_id: str = "QC-1", *, test_code: TestCode = TestCode.HIV_ANTIGEN_ANTIBODY,
                level: QcLevel = QcLevel.NORMAL, lot_number: str = "QC-2026-114",
                target_mean: Decimal = Decimal("100"), target_sd: Decimal = Decimal("5"),
                unit: str = "S/CO", expiry_date: date = date(2027, 6, 30),
                notes: str = "") -> QcLot:
    return QcLot(lot_id=lot_id, test_code=test_code, level=level, lot_number=lot_number,
                 target_mean=target_mean, target_sd=target_sd, unit=unit,
                 expiry_date=expiry_date, notes=notes)


def value_at_z(z: str) -> Decimal:
    """Measured value at exactly ``z`` SDs from the default lot mean."""
    return Decimal("100") + Decimal("5") * Decimal(z)


def run_moment(index: int) -> datetime:
    """The index-th daily QC moment, starting at RUN_AT."""
    return RUN_AT + timedelta(days=index)
