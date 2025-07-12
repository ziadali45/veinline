"""Laboratory internal quality control: material lots and Westgard rules.

Each screening test is watched with manufactured QC material at one or
more levels (low, normal, high). A lot carries the manufacturer's
assigned target mean and standard deviation for its analyte; every QC
run measures the material once and is scored against those targets.

Numbers are exact. Target mean, target SD, and measured values are
``Decimal`` (parsed from operator text, stored as canonical decimal
text, never binary floats), and a z-score ``(value - mean) / SD`` is
the exact ``Fraction`` those decimals define, so a value sitting
exactly on a 2s or 3s boundary is decided by arithmetic, not by
floating-point luck. Levey-Jennings summary statistics follow the same
rule: mean, sample variance, and bias are exact fractions; only the
standard deviation and CV% pass through a square root, and those are
``Decimal`` square roots of the exact variance at 28-digit precision.

Westgard-style multirules are evaluated over the run history of one
lot (a lot is one test at one level, so that history is exactly the
per-lot-and-level series), in performed order, for the latest run:

- ``1-2s`` warning: latest |z| exceeds 2.
- ``1-3s`` rejection: latest |z| exceeds 3.
- ``2-2s`` rejection: latest two z both exceed +2 or both exceed -2.
- ``R-4s`` rejection: latest two straddle the mean beyond 2s each
  way (one above +2, the other below -2; range exceeds 4s). Classic
  R-4s is within one analytical run across levels; here runs are
  recorded per lot, so the consecutive pair in the lot's own series
  is the documented adaptation.
- ``4-1s`` rejection: latest four all exceed +1 or all exceed -1.
- ``10x`` rejection: latest ten all on the same side of the mean
  (z strictly positive, or strictly negative; a zero breaks the run).

"Exceeds" is strict throughout: z of exactly 2.0 triggers nothing.
A rejection blocks release of donations whose panel includes that
test (see ``veinline.testing_store``); a warning is reported but
does not block, matching the classic inspect-don't-stop reading.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction

from veinline.failures import reject
from veinline.testing import TestCode
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_text

# A QC signal is an instrument reading (S/CO ratio, g/L, ...). The
# magnitude cap refuses keying accidents (a stray exponent) while
# leaving every real analyte far inside; precision is capped so the
# stored decimal text stays a label-sized value.
MAX_QC_MAGNITUDE = Decimal("1000000000")
MAX_QC_DIGITS = 15


class QcLevel(ParseableEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class QcVerdict(ParseableEnum):
    ACCEPT = "accept"
    WARNING = "warning"
    REJECT = "reject"

    @property
    def rank(self) -> int:
        return _VERDICT_RANKS[self]


_VERDICT_RANKS = {QcVerdict.ACCEPT: 0, QcVerdict.WARNING: 1, QcVerdict.REJECT: 2}

# Rule names in evaluation order; the first is the warning rule and
# the rest reject. Payloads spell them exactly like this.
WARNING_RULE = "1-2s"
REJECTION_RULES = ("1-3s", "2-2s", "R-4s", "4-1s", "10x")

# SD multiples the rules compare against, named for the rules.
ONE_SD, TWO_SD, THREE_SD = 1, 2, 3
TEN_X_RUNS = 10
MIN_SPREAD_RUNS = 2  # a sample SD needs at least a pair


def _reject_not_decimal(text: str, field: str) -> None:
    reject(f"{field} {text!r} is not a decimal number", f"invalid_{field}")


def parse_qc_decimal(text: str, field: str) -> Decimal:
    """Parse operator decimal text exactly, refusing float spellings.

    ``Decimal`` itself accepts ``NaN``/``Infinity`` and underscores;
    a QC reading is none of those, so they are refused with the same
    stable code as any other unusable number.
    """
    cleaned = text.strip()
    if "_" in cleaned or " " in cleaned:
        _reject_not_decimal(text, field)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        _reject_not_decimal(text, field)
    return require_qc_decimal(value, field)


def parse_exact_fraction(text: str, field: str) -> Fraction:
    """Operator decimal text as an exact fraction, never a float."""
    return Fraction(parse_qc_decimal(text, field))


def require_qc_decimal(value: Decimal, field: str) -> Decimal:
    """Refuse non-finite, over-precise, or absurd-magnitude decimals."""
    if not value.is_finite() or len(value.as_tuple().digits) > MAX_QC_DIGITS:
        reject(f"{field} {value} is not a usable QC number", f"invalid_{field}")
    if abs(value) > MAX_QC_MAGNITUDE:
        reject(f"{field} {value} is outside the accepted QC range", f"{field}_out_of_range")
    return value


def decimal_text(value: Decimal) -> str:
    """Canonical stored spelling: plain notation, no exponent."""
    return format(value.normalize(), "f") if value else "0"


@dataclass(frozen=True)
class QcLot:
    """One lot of QC material for one test at one level."""

    lot_id: str
    test_code: TestCode
    level: QcLevel
    lot_number: str
    target_mean: Decimal
    target_sd: Decimal
    unit: str
    expiry_date: date
    notes: str = ""

    def is_expired_on(self, on: date) -> bool:
        """Past expiry on ``on``; the expiry date itself is usable."""
        return self.expiry_date < on


def validate_qc_lot(lot: QcLot) -> QcLot:
    """Return a normalised lot, refusing unusable targets."""
    mean = require_qc_decimal(lot.target_mean, "target_mean")
    sd = require_qc_decimal(lot.target_sd, "target_sd")
    if sd <= 0:
        reject("target_sd must be positive; a zero SD scores nothing", "target_sd_not_positive")
    return replace(lot, lot_id=require_identifier(lot.lot_id, "lot_id"),
                   lot_number=require_text(lot.lot_number, "lot_number"),
                   target_mean=mean, target_sd=sd,
                   unit=require_text(lot.unit, "unit"), notes=lot.notes.strip())


@dataclass(frozen=True)
class QcRun:
    """One measured QC value against its lot's targets."""

    run_id: str
    lot_id: str
    value: Decimal
    performed_at: datetime
    performed_by: str
    notes: str = ""


def validate_qc_run(run: QcRun) -> QcRun:
    require_aware(run.performed_at, message="performed_at must carry a timezone")
    return replace(run, run_id=require_identifier(run.run_id, "run_id"),
                   lot_id=require_identifier(run.lot_id, "lot_id"),
                   value=require_qc_decimal(run.value, "value"),
                   performed_by=require_text(run.performed_by, "performed_by"),
                   notes=run.notes.strip())


def z_score(lot: QcLot, value: Decimal) -> Fraction:
    """Exact z of ``value`` against the lot's target mean and SD."""
    checked = require_qc_decimal(value, "value")
    return (Fraction(checked) - Fraction(lot.target_mean)) / Fraction(lot.target_sd)


@dataclass(frozen=True)
class QcEvaluation:
    """Verdict for the latest run of a series, with rules triggered."""

    verdict: QcVerdict
    rules: tuple[str, ...]
    z: Fraction


def _all_beyond(zs: Sequence[Fraction], count: int, bound: int) -> bool:
    """Latest ``count`` z all strictly beyond ``bound`` on one side."""
    if len(zs) < count:
        return False
    tail = zs[-count:]
    return all(z > bound for z in tail) or all(z < -bound for z in tail)


def evaluate_z_series(zs: Sequence[Fraction]) -> QcEvaluation:
    """Apply the Westgard-style rules to the latest z in ``zs``.

    The series is one lot's z-scores in performed order and must not
    be empty. Every triggered rule is reported, warning included, so
    a rejection that also crossed 2s says both; the verdict is the
    worst outcome among them.
    """
    if not zs:
        reject("a QC evaluation needs at least one run", "qc_series_empty")
    latest = zs[-1]
    rules: list[str] = []
    if abs(latest) > TWO_SD:
        rules.append(WARNING_RULE)
    if abs(latest) > THREE_SD:
        rules.append("1-3s")
    if _all_beyond(zs, TWO_SD, TWO_SD):
        rules.append("2-2s")
    if len(zs) >= TWO_SD and ((zs[-2] > TWO_SD and latest < -TWO_SD)
                              or (zs[-2] < -TWO_SD and latest > TWO_SD)):
        rules.append("R-4s")
    if _all_beyond(zs, 4, ONE_SD):
        rules.append("4-1s")
    if _all_beyond(zs, TEN_X_RUNS, 0):  # ten same-side runs, zero breaks it
        rules.append("10x")
    if any(rule in REJECTION_RULES for rule in rules):
        verdict = QcVerdict.REJECT
    elif rules:
        verdict = QcVerdict.WARNING
    else:
        verdict = QcVerdict.ACCEPT
    return QcEvaluation(verdict, tuple(rules), latest)


@dataclass(frozen=True)
class LeveyJenningsSummary:
    """Chart statistics over a lot's measured values.

    ``mean``, ``variance`` (sample, n-1), ``bias`` (mean minus the
    assigned target mean), and ``bias_percent`` are exact fractions.
    ``sd`` and ``cv_percent`` need a square root and are Decimals at
    28-digit precision. With fewer than two runs the spread fields
    are ``None`` rather than a fabricated zero; a zero mean makes
    CV% undefined and a zero target makes bias% undefined.
    """

    count: int
    mean: Fraction | None
    variance: Fraction | None
    sd: Decimal | None
    cv_percent: Decimal | None
    bias: Fraction | None
    bias_percent: Fraction | None


@contextmanager
def decimal_context() -> Iterator[None]:
    """28-digit decimal precision: the one rounding rule for QC."""
    with localcontext() as context:
        context.prec = 28
        yield


def fraction_decimal(value: Fraction) -> Decimal:
    """Decimal of an exact fraction at 28-digit precision."""
    with decimal_context():
        return Decimal(value.numerator) / Decimal(value.denominator)


def _decimal_sqrt(value: Fraction) -> Decimal:
    with decimal_context():
        return fraction_decimal(value).sqrt()


def summarise_values(lot: QcLot, values: Sequence[Decimal]) -> LeveyJenningsSummary:
    """Levey-Jennings statistics for ``values`` against ``lot``."""
    if not values:
        return LeveyJenningsSummary(0, None, None, None, None, None, None)
    exact = [Fraction(require_qc_decimal(value, "value")) for value in values]
    mean = sum(exact, Fraction(0)) / len(exact)
    bias = mean - Fraction(lot.target_mean)
    bias_percent = None if lot.target_mean == 0 else bias / Fraction(lot.target_mean) * 100
    if len(exact) < MIN_SPREAD_RUNS:
        return LeveyJenningsSummary(len(exact), mean, None, None, None, bias, bias_percent)
    variance = sum(((value - mean) ** 2 for value in exact), Fraction(0)) / (len(exact) - 1)
    sd = _decimal_sqrt(variance)
    cv = None
    if mean != 0:
        with decimal_context():
            cv = abs(sd / fraction_decimal(mean) * 100)
    return LeveyJenningsSummary(len(exact), mean, variance, sd, cv, bias, bias_percent)
