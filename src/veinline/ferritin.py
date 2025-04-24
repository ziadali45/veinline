"""Donor iron management: ferritin results, status, and advice.

Ferritin is stored as an exact ``Fraction`` of ng/mL, never a float:
a result sitting on a classification boundary must classify the same
way on every machine, and the trend slope derived from results is
exact for the same reason. Classification thresholds (ng/mL) are
service policy, documented here and nowhere else:

===========  ============  ============  ==============
status       female        male          unspecified
===========  ============  ============  ==============
deficient    < 15          < 15          < 15
borderline   15 to < 30    15 to < 50    15 to < 50
adequate     30 to 150     50 to 300     50 to 150
high         > 150         > 300         > 150
===========  ============  ============  ==============

The deficient line is the widely used 15 ng/mL iron-deficiency
cut-off for both sexes. Borderline runs to the lower end of each
sex's usual reference range, and high starts above its upper end.
An unspecified sex takes the cautious reading of both: the wider
borderline band and the lower high line, so no donor is called
adequate or merely high on an assumption about their sex.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.validation import ParseableEnum, require_identifier, require_text

# Outside this band a ferritin reading is a data-entry error (wrong
# unit, misplaced decimal), not a donor result, so it is refused
# rather than classified. The floor is exclusive: zero is no assay.
MAX_PLAUSIBLE_FERRITIN_NG_ML = Fraction(2000)


class IronStatus(ParseableEnum):
    DEFICIENT = "deficient"
    BORDERLINE = "borderline"
    ADEQUATE = "adequate"
    HIGH = "high"

    @property
    def at_risk(self) -> bool:
        """Deficient and borderline donors need action, not routine recall."""
        return self in (IronStatus.DEFICIENT, IronStatus.BORDERLINE)


@dataclass(frozen=True)
class IronThresholds:
    """Boundary lines for one sex; see the module table."""

    deficient_below: Fraction
    adequate_from: Fraction
    high_above: Fraction


_THRESHOLDS: dict[Sex, IronThresholds] = {
    Sex.FEMALE: IronThresholds(Fraction(15), Fraction(30), Fraction(150)),
    Sex.MALE: IronThresholds(Fraction(15), Fraction(50), Fraction(300)),
    Sex.UNSPECIFIED: IronThresholds(Fraction(15), Fraction(50), Fraction(150)),
}


def thresholds_for(sex: Sex) -> IronThresholds:
    return _THRESHOLDS[sex]


def classify_iron(ferritin_ng_ml: Fraction, sex: Sex) -> IronStatus:
    """Classify one exact ferritin value against ``sex`` thresholds."""
    lines = thresholds_for(sex)
    if ferritin_ng_ml < lines.deficient_below:
        return IronStatus.DEFICIENT
    if ferritin_ng_ml < lines.adequate_from:
        return IronStatus.BORDERLINE
    if ferritin_ng_ml > lines.high_above:
        return IronStatus.HIGH
    return IronStatus.ADEQUATE


def parse_ferritin(text: str) -> Fraction:
    """Parse an exact ng/mL value such as ``12.5``; floats never enter."""
    try:
        value = Fraction(text.strip())
    except (ValueError, ZeroDivisionError):
        reject(f"ferritin {text!r} is not a number of ng/mL", "bad_ferritin")
    return require_plausible_ferritin(value)


def require_plausible_ferritin(value: Fraction) -> Fraction:
    if not isinstance(value, Fraction):
        reject("ferritin must be an exact Fraction of ng/mL", "ferritin_not_exact")
    if not Fraction(0) < value <= MAX_PLAUSIBLE_FERRITIN_NG_ML:
        reject(f"ferritin {value} ng/mL is outside the recordable range",
               "implausible_ferritin")
    return value


@dataclass(frozen=True)
class FerritinResult:
    """One assayed ferritin result for one donor on one date."""

    result_id: str
    donor_id: str
    ferritin_ng_ml: Fraction
    assayed_on: date
    assay: str
    recorded_by: str
    notes: str = ""

    def status(self, sex: Sex) -> IronStatus:
        return classify_iron(self.ferritin_ng_ml, sex)


def validate_result(result: FerritinResult, *, today: date) -> FerritinResult:
    """Return a normalised result, refusing implausible captures."""
    require_plausible_ferritin(result.ferritin_ng_ml)
    if result.assayed_on > today:
        reject(f"assayed_on {result.assayed_on.isoformat()} is in the future",
               "future_assayed_on")
    return replace(result, result_id=require_identifier(result.result_id, "result_id"),
                   donor_id=require_identifier(result.donor_id, "donor_id"),
                   assay=require_text(result.assay, "assay"),
                   recorded_by=require_text(result.recorded_by, "actor"),
                   notes=result.notes.strip())
