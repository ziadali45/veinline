"""Named-drug deferral catalogue for advanced donor eligibility.

Washout windows run from the last dose; a platelet-only drug bars
platelet donation inside its window but not whole blood. Split out
of ``eligibility_adv``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.eligibility_common import (
    AdvFinding,
    FindingKind,
    catalogue_entry,
    clean_code,
    collect_finding,
    dated_finding,
    open_ended_finding,
    require_not_future,
)
from veinline.failures import reject


@dataclass(frozen=True)
class Medication:
    """One named drug in the deferral database.

    ``washout_days`` runs from the last dose; None means the drug
    defers permanently however long ago it was taken. A
    ``platelet_only`` drug bars platelet donation inside its window
    but not whole blood, because the risk is to the platelet product.
    """

    code: str
    name: str
    category: str
    washout_days: int | None
    platelet_only: bool
    basis: str


def _med(code: str, name: str, category: str, days: int | None, basis: str,
         *, platelet_only: bool = False) -> Medication:
    return Medication(code, name, category, days, platelet_only, basis)


def _antiplatelet(code: str, name: str, days: int, basis: str) -> Medication:
    return _med(code, name, "antiplatelet", days, basis, platelet_only=True)


MEDICATIONS: tuple[Medication, ...] = (
    _med("isotretinoin", "Isotretinoin", "teratogen", 30, "recipient teratogenicity"),
    _med("finasteride", "Finasteride", "teratogen", 30, "recipient teratogenicity"),
    _med("dutasteride", "Dutasteride", "teratogen", 180, "long half-life teratogen"),
    _med("acitretin", "Acitretin", "teratogen", 1095, "stored in fat; 3-year washout"),
    _med("etretinate", "Etretinate", "teratogen", None, "indefinite fat storage"),
    _med("methotrexate", "Methotrexate", "immunosuppressant", 90, "immune suppression"),
    _med("leflunomide", "Leflunomide", "immunosuppressant", 730, "enterohepatic recycling"),
    _med("mycophenolate", "Mycophenolate", "immunosuppressant", 42, "immune suppression"),
    _med("warfarin", "Warfarin", "anticoagulant", 7, "bleeding risk until INR normal"),
    _med("apixaban", "Apixaban", "anticoagulant", 3, "direct factor Xa inhibition"),
    _med("rivaroxaban", "Rivaroxaban", "anticoagulant", 3, "direct factor Xa inhibition"),
    _med("dabigatran", "Dabigatran", "anticoagulant", 3, "direct thrombin inhibition"),
    _med("heparin", "Heparin", "anticoagulant", 1, "short-acting anticoagulation"),
    _antiplatelet("clopidogrel", "Clopidogrel", 14, "irreversible P2Y12 blockade"),
    _antiplatelet("prasugrel", "Prasugrel", 14, "irreversible P2Y12 blockade"),
    _antiplatelet("ticagrelor", "Ticagrelor", 7, "reversible P2Y12 blockade"),
    _antiplatelet("aspirin", "Aspirin", 3, "irreversible COX-1 blockade"),
    _antiplatelet("ibuprofen", "Ibuprofen", 1, "reversible COX blockade"),
    _med("amoxicillin", "Amoxicillin", "antibiotic", 7, "infection resolved, course finished"),
    _med("pituitary_growth_hormone", "Pituitary growth hormone", "other", None,
         "prion risk from human pituitary extract"),
)

_MEDICATION_INDEX = {medication.code: medication for medication in MEDICATIONS}


def medication_by_code(code: str) -> Medication:
    """One catalogue drug by code; an unknown code refuses (exit 2)."""
    return catalogue_entry(_MEDICATION_INDEX, code, "medication", "unknown_medication")


def medications_in_category(category: str | None) -> tuple[Medication, ...]:
    """Catalogue drugs, optionally one category; unknown refuses."""
    if category is None:
        return MEDICATIONS
    cleaned = clean_code(category)
    chosen = tuple(med for med in MEDICATIONS if med.category == cleaned)
    if not chosen:
        valid = ", ".join(sorted({med.category for med in MEDICATIONS}))
        reject(f"unknown medication category {category!r}; expected one of {valid}",
               "unknown_medication_category")
    return chosen


@dataclass(frozen=True)
class MedicationUseAdv:
    code: str
    last_taken_on: date | None = None
    still_taking: bool = False


def _merged_uses(uses: tuple[MedicationUseAdv, ...]) -> tuple[MedicationUseAdv, ...]:
    """One entry per drug: still taking wins, else the latest dose."""
    merged: dict[str, MedicationUseAdv] = {}
    for use in uses:
        code = medication_by_code(use.code).code
        current = merged.get(code)
        rank = (use.still_taking, use.last_taken_on or date.min)
        if current is None or rank > (current.still_taking,
                                      current.last_taken_on or date.min):
            merged[code] = MedicationUseAdv(code, use.last_taken_on, use.still_taking)
    return tuple(merged[code] for code in sorted(merged))


def medication_findings(uses: tuple[MedicationUseAdv, ...], *, on: date,
                        for_platelets: bool = False) -> tuple[AdvFinding, ...]:
    """Deferral findings for the named drugs a donor reports."""
    findings: list[AdvFinding] = []
    for use in _merged_uses(uses):
        medication = medication_by_code(use.code)
        if use.still_taking and use.last_taken_on is not None:
            reject(f"{medication.code}: still taking and a last dose cannot both hold",
                   "ambiguous_medication")
        if not use.still_taking and use.last_taken_on is None:
            reject(f"{medication.code}: give a last-dose date or still taking",
                   "incomplete_medication")
        require_not_future(use.last_taken_on, on, "last_taken_on")
        if medication.platelet_only and not for_platelets:
            continue
        code = f"medication_{medication.code}"
        if medication.washout_days is None:
            findings.append(AdvFinding(
                code, "medication", FindingKind.PERMANENT, use.last_taken_on, None,
                f"{medication.name}: {medication.basis}; permanent deferral"))
        elif use.still_taking:
            findings.append(open_ended_finding(
                code, "medication", f"still taking {medication.name}; "
                f"{medication.washout_days}-day washout has not started"))
        elif use.last_taken_on is not None:
            finding = dated_finding(code, "medication", use.last_taken_on,
                             medication.washout_days, on, detail=
                             f"last {medication.name} dose {use.last_taken_on}; "
                             f"{medication.washout_days}-day washout")
            collect_finding(findings, finding)
    return tuple(findings)
