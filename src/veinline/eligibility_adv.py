"""Advanced donor eligibility: exact deferral windows, one decision.

The deeper bench beside ``donors``/``deferral_rules``: a named-drug
database, malaria travel by region and stay, tattoo/piercing setting,
pregnancy/breastfeeding outcome, cardiovascular criteria, and an
individual risk assessment questionnaire with exact scoring. Windows
are whole days from a named anchor; a dated finding bars donation
strictly before ``anchor + days``. Permanent findings dominate;
open-ended ones (pregnant now, drug still taken) carry a review date
instead of an earliest date. Durations are conservative policy
defaults in catalogues below; assessments keep the catalogue version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.validation import ParseableEnum, require_int_range

CATALOGUE_VERSION = "2026.1"
# Open-ended findings are reviewed, not left standing.
REVIEW_DAYS = 28


class FindingKind(ParseableEnum):
    TEMPORARY = "temporary"
    PERMANENT = "permanent"
    OPEN_ENDED = "open_ended"


@dataclass(frozen=True)
class AdvFinding:
    """One triggered rule: what bars donation, and until when.

    ``eligible_on`` is None for permanent and open-ended findings;
    ``kind`` tells those apart. ``anchor_on`` is the date the window
    ran from, None when there is no such date (still taking a drug,
    currently pregnant, a blood-pressure reading today).
    """

    code: str
    category: str
    kind: FindingKind
    anchor_on: date | None
    eligible_on: date | None
    detail: str


def _dated(code: str, category: str, anchor: date, days: int, on: date,
           *, detail: str) -> AdvFinding | None:
    eligible_on = anchor + timedelta(days=days)
    if on >= eligible_on:
        return None
    return AdvFinding(code, category, FindingKind.TEMPORARY, anchor, eligible_on, detail)


def _require_not_future(anchor: date | None, on: date, field: str) -> None:
    if anchor is not None and anchor > on:
        reject(f"{field} {anchor} is after the assessment date {on}",
               "eligibility_date_in_future")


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
    _med("clopidogrel", "Clopidogrel", "antiplatelet", 14, "irreversible P2Y12 blockade",
         platelet_only=True),
    _med("prasugrel", "Prasugrel", "antiplatelet", 14, "irreversible P2Y12 blockade",
         platelet_only=True),
    _med("ticagrelor", "Ticagrelor", "antiplatelet", 7, "reversible P2Y12 blockade",
         platelet_only=True),
    _med("aspirin", "Aspirin", "antiplatelet", 3, "irreversible COX-1 blockade",
         platelet_only=True),
    _med("ibuprofen", "Ibuprofen", "antiplatelet", 1, "reversible COX blockade",
         platelet_only=True),
    _med("amoxicillin", "Amoxicillin", "antibiotic", 7, "infection resolved, course finished"),
    _med("pituitary_growth_hormone", "Pituitary growth hormone", "other", None,
         "prion risk from human pituitary extract"),
)

_MEDICATION_INDEX = {medication.code: medication for medication in MEDICATIONS}


def medication_by_code(code: str) -> Medication:
    """One catalogue drug by code; an unknown code refuses (exit 2)."""
    cleaned = code.strip().lower().replace("-", "_").replace(" ", "_")
    medication = _MEDICATION_INDEX.get(cleaned)
    if medication is None:
        valid = ", ".join(sorted(_MEDICATION_INDEX))
        reject(f"unknown medication {code!r}; expected one of {valid}", "unknown_medication")
    return medication


def medications_in_category(category: str | None) -> tuple[Medication, ...]:
    """Catalogue drugs, optionally one category; unknown refuses."""
    if category is None:
        return MEDICATIONS
    cleaned = category.strip().lower().replace("-", "_").replace(" ", "_")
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
        _require_not_future(use.last_taken_on, on, "last_taken_on")
        if medication.platelet_only and not for_platelets:
            continue
        code = f"medication_{medication.code}"
        if medication.washout_days is None:
            findings.append(AdvFinding(
                code, "medication", FindingKind.PERMANENT, use.last_taken_on, None,
                f"{medication.name}: {medication.basis}; permanent deferral"))
        elif use.still_taking:
            findings.append(AdvFinding(
                code, "medication", FindingKind.OPEN_ENDED, None, None,
                f"still taking {medication.name}; {medication.washout_days}-day "
                "washout has not started"))
        elif use.last_taken_on is not None:
            finding = _dated(code, "medication", use.last_taken_on,
                             medication.washout_days, on, detail=
                             f"last {medication.name} dose {use.last_taken_on}; "
                             f"{medication.washout_days}-day washout")
            if finding is not None:
                findings.append(finding)
    return tuple(findings)

class MalariaRisk(ParseableEnum):
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"
    NONE = "none"


@dataclass(frozen=True)
class TravelRegion:
    code: str
    name: str
    malaria_risk: MalariaRisk


def _region(code: str, name: str, risk: MalariaRisk) -> TravelRegion:
    return TravelRegion(code, name, risk)


TRAVEL_REGIONS: tuple[TravelRegion, ...] = (
    _region("west_africa", "West Africa", MalariaRisk.HIGH),
    _region("east_africa", "East Africa", MalariaRisk.HIGH),
    _region("central_africa", "Central Africa", MalariaRisk.HIGH),
    _region("mozambique", "Mozambique", MalariaRisk.HIGH),
    _region("papua_new_guinea", "Papua New Guinea", MalariaRisk.HIGH),
    _region("amazon_basin", "Amazon basin", MalariaRisk.HIGH),
    _region("south_asia", "South Asia", MalariaRisk.MODERATE),
    _region("southeast_asia", "Southeast Asia", MalariaRisk.MODERATE),
    _region("central_america", "Central America", MalariaRisk.MODERATE),
    _region("hispaniola", "Hispaniola", MalariaRisk.MODERATE),
    _region("middle_east_rural", "Rural Middle East", MalariaRisk.LOW),
    _region("andean_south_america", "Andean South America", MalariaRisk.LOW),
    _region("oceania_islands", "Oceania islands", MalariaRisk.LOW),
    _region("europe", "Europe", MalariaRisk.NONE),
)

_REGION_INDEX = {region.code: region for region in TRAVEL_REGIONS}

# Deferral days after return, by risk and stay band in nights:
# under a week, a week to four weeks, one to six months, over six
# months (long residence in an endemic region defers for years,
# because partial immunity can mask parasitaemia).
_TRAVEL_DAYS: dict[MalariaRisk, tuple[int, int, int, int]] = {
    MalariaRisk.HIGH: (90, 90, 180, 1095),
    MalariaRisk.MODERATE: (30, 30, 90, 365),
    MalariaRisk.LOW: (0, 0, 30, 90),
    MalariaRisk.NONE: (0, 0, 0, 0),
}
FEVER_AFTER_TRAVEL_DAYS = 365
INCOMPLETE_PROPHYLAXIS_DAYS = 28
_STAY_BAND_STARTS = (7, 28, 183)  # nights where the next band begins


def travel_region_by_code(code: str) -> TravelRegion:
    cleaned = code.strip().lower().replace("-", "_").replace(" ", "_")
    region = _REGION_INDEX.get(cleaned)
    if region is None:
        valid = ", ".join(sorted(_REGION_INDEX))
        reject(f"unknown travel region {code!r}; expected one of {valid}",
               "unknown_travel_region")
    return region


def travel_deferral_days(region: TravelRegion, nights: int, *,
                         fever_after_return: bool = False,
                         prophylaxis_completed: bool = True) -> int:
    """Exact malaria deferral for one trip, before dating it."""
    require_int_range(nights, "travel_nights", minimum=1, maximum=3650,
                      code="implausible_travel_nights")
    if region.malaria_risk is MalariaRisk.NONE and (fever_after_return
                                                    or not prophylaxis_completed):
        reject(f"{region.code} carries no malaria risk; fever/prophylaxis flags "
               "do not apply", "travel_flags_without_risk")
    band = sum(nights >= start for start in _STAY_BAND_STARTS)
    days = _TRAVEL_DAYS[region.malaria_risk][band]
    if fever_after_return:
        days = max(days, FEVER_AFTER_TRAVEL_DAYS)
    if not prophylaxis_completed:
        days += INCOMPLETE_PROPHYLAXIS_DAYS
    return days


@dataclass(frozen=True)
class TravelInput:
    region: str
    returned_on: date
    nights: int
    fever_after_return: bool = False
    prophylaxis_completed: bool = True


def travel_findings(trips: tuple[TravelInput, ...], *, on: date) -> tuple[AdvFinding, ...]:
    """One finding per region visited, anchored to the latest return."""
    latest: dict[str, TravelInput] = {}
    for trip in trips:
        region = travel_region_by_code(trip.region)
        _require_not_future(trip.returned_on, on, "returned_on")
        current = latest.get(region.code)
        if current is None or (trip.returned_on, trip.nights) > (current.returned_on,
                                                                  current.nights):
            latest[region.code] = trip
    findings: list[AdvFinding] = []
    for code in sorted(latest):
        trip = latest[code]
        region = travel_region_by_code(code)
        days = travel_deferral_days(
            region, trip.nights, fever_after_return=trip.fever_after_return,
            prophylaxis_completed=trip.prophylaxis_completed)
        if days == 0:
            continue
        detail = (f"returned from {region.name} ({region.malaria_risk.value} malaria "
                  f"risk) on {trip.returned_on} after {trip.nights} nights; "
                  f"{days}-day deferral")
        if trip.fever_after_return:
            detail += "; fever after return"
        if not trip.prophylaxis_completed:
            detail += "; prophylaxis course incomplete"
        finding = _dated(f"malaria_travel_{code}", "travel", trip.returned_on, days,
                         on, detail=detail)
        if finding is not None:
            findings.append(finding)
    return tuple(findings)


class BodyArtKind(ParseableEnum):
    TATTOO = "tattoo"
    PIERCING = "piercing"
    PERMANENT_MAKEUP = "permanent_makeup"


BODY_ART_DEFERRAL_DAYS = 120


@dataclass(frozen=True)
class BodyArtInput:
    """One tattoo/piercing: when, and whether the setting was sterile.

    A licensed setting using single-use sterile equipment carries no
    deferral in this policy; an unlicensed or unknown setting defers
    for the full window, and a mucosal piercing defers regardless of
    setting because the site cannot be kept sterile while it heals.
    """

    kind: BodyArtKind
    on: date
    licensed_sterile: bool
    mucosal: bool = False


def body_art_deferral_days(entry: BodyArtInput) -> int:
    if entry.mucosal and entry.kind is not BodyArtKind.PIERCING:
        reject("only a piercing can be mucosal", "mucosal_only_piercing")
    if entry.mucosal or not entry.licensed_sterile:
        return BODY_ART_DEFERRAL_DAYS
    return 0


def body_art_findings(entries: tuple[BodyArtInput, ...], *,
                      on: date) -> tuple[AdvFinding, ...]:
    """Latest barring finding per body-art code."""
    latest: dict[str, AdvFinding] = {}
    for entry in entries:
        _require_not_future(entry.on, on, "body_art_on")
        days = body_art_deferral_days(entry)
        if days == 0:
            continue
        suffix = "_mucosal" if entry.mucosal else ""
        setting = "mucosal" if entry.mucosal else "unlicensed or unknown setting"
        finding = _dated(f"{entry.kind.value}{suffix}_recent", "body_art", entry.on,
                         days, on, detail=f"{entry.kind.value} on {entry.on} "
                         f"({setting}); {days}-day deferral")
        if finding is None:
            continue
        current = latest.get(finding.code)
        if current is None or (finding.eligible_on or date.min) > (
                current.eligible_on or date.min):
            latest[finding.code] = finding
    return tuple(latest[code] for code in sorted(latest))


DELIVERY_DEFERRAL_DAYS = 182
WEANING_DEFERRAL_DAYS = 28
# Pregnancy ending without delivery, by gestation at the end:
# under 12 weeks, 12 to 23 weeks, 24 weeks or more (stillbirth).
_EARLY_END_WEEKS, _LATE_END_WEEKS = 12, 24
_PREGNANCY_END_DAYS = (28, 90, 182)


@dataclass(frozen=True)
class ReproductiveInput:
    """Pregnancy, delivery, pregnancy loss, and breastfeeding facts.

    At most one of ``pregnant``, ``delivered_on``, and
    ``pregnancy_ended_on`` describes the latest pregnancy;
    breastfeeding is tracked beside it because the weaning interval
    and the delivery interval run concurrently and the later of the
    two governs, which the overall decision takes as a maximum.
    """

    pregnant: bool = False
    delivered_on: date | None = None
    delivery_mode: str = ""
    pregnancy_ended_on: date | None = None
    gestation_weeks: int | None = None
    breastfeeding: bool = False
    weaned_on: date | None = None


def _validate_reproductive(entry: ReproductiveInput, on: date) -> None:
    states = sum((entry.pregnant, entry.delivered_on is not None,
                  entry.pregnancy_ended_on is not None))
    if states > 1:
        reject("pregnant, delivered, and pregnancy-ended cannot combine",
               "conflicting_pregnancy_answer")
    if entry.breastfeeding and entry.weaned_on is not None:
        reject("currently breastfeeding and a weaning date cannot both hold",
               "conflicting_breastfeeding_answer")
    if entry.delivered_on is not None and entry.delivery_mode not in (
            "vaginal", "caesarean"):
        reject("delivery needs mode vaginal or caesarean", "unknown_delivery_mode")
    if entry.delivered_on is None and entry.delivery_mode:
        reject("delivery mode given without a delivery date",
               "incomplete_delivery_answer")
    if (entry.pregnancy_ended_on is None) != (entry.gestation_weeks is None):
        reject("pregnancy end needs both its date and gestation weeks",
               "incomplete_pregnancy_end_answer")
    if entry.gestation_weeks is not None:
        require_int_range(entry.gestation_weeks, "gestation_weeks", minimum=4,
                          maximum=42, code="implausible_gestation_weeks")
    if (entry.delivered_on is not None and entry.weaned_on is not None
            and entry.weaned_on < entry.delivered_on):
        reject("weaning date is before the delivery it followed",
               "weaned_before_delivery")
    for field, anchor in (("delivered_on", entry.delivered_on),
                          ("pregnancy_ended_on", entry.pregnancy_ended_on),
                          ("weaned_on", entry.weaned_on)):
        _require_not_future(anchor, on, field)


def reproductive_findings(entry: ReproductiveInput, *,
                          on: date) -> tuple[AdvFinding, ...]:
    """Pregnancy/breastfeeding deferrals with exact intervals."""
    _validate_reproductive(entry, on)
    findings: list[AdvFinding] = []
    if entry.pregnant:
        findings.append(AdvFinding("pregnancy_current", "reproductive",
                                   FindingKind.OPEN_ENDED, None, None,
                                   "currently pregnant; re-screen after delivery"))
    if entry.delivered_on is not None:
        finding = _dated("recent_delivery", "reproductive", entry.delivered_on,
                         DELIVERY_DEFERRAL_DAYS, on,
                         detail=f"{entry.delivery_mode} delivery on "
                         f"{entry.delivered_on}; {DELIVERY_DEFERRAL_DAYS}-day deferral")
        if finding is not None:
            findings.append(finding)
    if entry.pregnancy_ended_on is not None and entry.gestation_weeks is not None:
        band = (0 if entry.gestation_weeks < _EARLY_END_WEEKS
                else 1 if entry.gestation_weeks < _LATE_END_WEEKS else 2)
        days = _PREGNANCY_END_DAYS[band]
        finding = _dated("pregnancy_ended_recent", "reproductive",
                         entry.pregnancy_ended_on, days, on,
                         detail=f"pregnancy ended at {entry.gestation_weeks} weeks "
                         f"on {entry.pregnancy_ended_on}; {days}-day deferral")
        if finding is not None:
            findings.append(finding)
    if entry.breastfeeding:
        findings.append(AdvFinding("breastfeeding_current", "reproductive",
                                   FindingKind.OPEN_ENDED, None, None,
                                   "currently breastfeeding; re-screen after weaning"))
    if entry.weaned_on is not None:
        finding = _dated("breastfeeding_recently_ended", "reproductive",
                         entry.weaned_on, WEANING_DEFERRAL_DAYS, on,
                         detail=f"breastfeeding ended {entry.weaned_on}; "
                         f"{WEANING_DEFERRAL_DAYS}-day deferral")
        if finding is not None:
            findings.append(finding)
    return tuple(findings)


# Cardiovascular history catalogue: code -> (kind, days from the
# event for temporary items, wording). Permanent items are conditions
# where donation's volume shift is itself the risk; temporary items
# run from the procedure/event date the donor reports.
_CARDIO_HISTORY: dict[str, tuple[FindingKind, int | None, str]] = {
    "myocardial_infarction": (FindingKind.PERMANENT, None, "history of myocardial infarction"),
    "stroke": (FindingKind.PERMANENT, None, "history of stroke"),
    "heart_failure": (FindingKind.PERMANENT, None, "heart failure"),
    "angina": (FindingKind.PERMANENT, None, "angina"),
    "severe_valve_disease": (FindingKind.PERMANENT, None, "severe valve disease"),
    "cardiac_surgery": (FindingKind.TEMPORARY, 182, "cardiac surgery"),
    "coronary_stent": (FindingKind.TEMPORARY, 365, "coronary stent"),
    "pacemaker_implant": (FindingKind.TEMPORARY, 182, "pacemaker implant"),
    "recent_chest_pain": (FindingKind.TEMPORARY, 28, "recent chest pain"),
    "recent_syncope": (FindingKind.TEMPORARY, 28, "recent fainting episode"),
    "uncontrolled_hypertension": (FindingKind.OPEN_ENDED, None,
                                   "hypertension not yet controlled"),
    "arrhythmia_under_investigation": (FindingKind.OPEN_ENDED, None,
                                        "arrhythmia under investigation"),
}

SYSTOLIC_ACCEPT = (90, 180)
DIASTOLIC_ACCEPT = (50, 100)
PULSE_ACCEPT = (50, 100)
ATHLETE_PULSE_MINIMUM = 40
SEVERE_SYSTOLIC, SEVERE_DIASTOLIC = 200, 120


@dataclass(frozen=True)
class CardioInput:
    """Today's vitals plus declared cardiovascular history.

    Blood pressure is both numbers or neither: a lone systolic is a
    misread form, not half a measurement. ``history`` holds catalogue
    codes; ``last_event_on`` anchors the temporary ones (the most
    recent procedure or episode) and is required when any is present.
    Controlled hypertension alone is not a finding: today's reading
    judges it.
    """

    systolic_mmhg: int | None = None
    diastolic_mmhg: int | None = None
    pulse_bpm: int | None = None
    athlete: bool = False
    history: tuple[str, ...] = ()
    last_event_on: date | None = None


def _cardio_vital_findings(entry: CardioInput) -> list[AdvFinding]:
    findings: list[AdvFinding] = []
    if (entry.systolic_mmhg is None) != (entry.diastolic_mmhg is None):
        reject("blood pressure needs both systolic and diastolic",
               "incomplete_blood_pressure")
    if entry.systolic_mmhg is not None and entry.diastolic_mmhg is not None:
        systolic, diastolic = entry.systolic_mmhg, entry.diastolic_mmhg
        require_int_range(systolic, "systolic_mmhg", minimum=60, maximum=260,
                          code="implausible_systolic")
        require_int_range(diastolic, "diastolic_mmhg", minimum=30, maximum=160,
                          code="implausible_diastolic")
        if systolic <= diastolic:
            reject(f"systolic {systolic} must exceed diastolic {diastolic}",
                   "implausible_blood_pressure")
        severe = systolic >= SEVERE_SYSTOLIC or diastolic >= SEVERE_DIASTOLIC
        in_range = (SYSTOLIC_ACCEPT[0] <= systolic <= SYSTOLIC_ACCEPT[1]
                    and DIASTOLIC_ACCEPT[0] <= diastolic <= DIASTOLIC_ACCEPT[1])
        if severe or not in_range:
            code = "blood_pressure_severe" if severe else "blood_pressure_out_of_range"
            findings.append(AdvFinding(
                code, "cardiovascular", FindingKind.OPEN_ENDED, None, None,
                f"blood pressure {systolic}/{diastolic} mmHg outside accepted "
                f"{SYSTOLIC_ACCEPT[0]}-{SYSTOLIC_ACCEPT[1]}/"
                f"{DIASTOLIC_ACCEPT[0]}-{DIASTOLIC_ACCEPT[1]}; medical review"))
    if entry.pulse_bpm is not None:
        require_int_range(entry.pulse_bpm, "pulse_bpm", minimum=30, maximum=200,
                          code="implausible_pulse")
        minimum = ATHLETE_PULSE_MINIMUM if entry.athlete else PULSE_ACCEPT[0]
        if not minimum <= entry.pulse_bpm <= PULSE_ACCEPT[1]:
            findings.append(AdvFinding(
                "pulse_out_of_range", "cardiovascular", FindingKind.OPEN_ENDED,
                None, None, f"pulse {entry.pulse_bpm} bpm outside accepted "
                f"{minimum}-{PULSE_ACCEPT[1]}; medical review"))
    return findings


def cardio_findings(entry: CardioInput, *, on: date) -> tuple[AdvFinding, ...]:
    """Cardiovascular deferrals from vitals and declared history."""
    _require_not_future(entry.last_event_on, on, "last_event_on")
    findings = _cardio_vital_findings(entry)
    for code in sorted(set(entry.history)):
        cleaned = code.strip().lower().replace("-", "_").replace(" ", "_")
        catalogue = _CARDIO_HISTORY.get(cleaned)
        if catalogue is None:
            valid = ", ".join(sorted(_CARDIO_HISTORY))
            reject(f"unknown cardiovascular history {code!r}; expected one of {valid}",
                   "unknown_cardio_history")
        kind, days, wording = catalogue
        if kind is FindingKind.TEMPORARY:
            if entry.last_event_on is None or days is None:
                reject(f"{cleaned} needs the date it occurred",
                       "incomplete_cardio_history")
            finding = _dated(f"cardio_{cleaned}", "cardiovascular",
                             entry.last_event_on, days, on,
                             detail=f"{wording} on {entry.last_event_on}; "
                             f"{days}-day deferral")
            if finding is not None:
                findings.append(finding)
        else:
            findings.append(AdvFinding(f"cardio_{cleaned}", "cardiovascular", kind,
                                       entry.last_event_on, None, wording))
    return tuple(findings)


@dataclass(frozen=True)
class IraQuestion:
    """One individual-risk-assessment question and its exact weight.

    ``hard_days`` is a floor deferral this answer imposes whatever
    the total score says (None with ``permanent`` for the one answer
    that defers for life); ordinary answers only move the score.
    """

    code: str
    prompt: str
    points: int
    hard_days: int | None = None
    permanent: bool = False


IRA_QUESTIONS: tuple[IraQuestion, ...] = (
    IraQuestion("new_partner_3m", "New sexual partner in the last 3 months", 10),
    IraQuestion("multiple_partners_3m", "More than one partner in the last 3 months", 15),
    IraQuestion("anal_sex_without_condom_3m",
                "Anal sex without a condom in the last 3 months", 25),
    IraQuestion("partner_hiv_positive", "Partner living with HIV", 40, hard_days=90),
    IraQuestion("recent_sti_3m", "Sexually transmitted infection in the last 3 months",
                30, hard_days=90),
    IraQuestion("sex_for_money_or_drugs", "Sex exchanged for money or drugs", 30),
    IraQuestion("injecting_drug_use_ever", "Ever injected non-prescribed drugs", 50,
                permanent=True),
    IraQuestion("partner_injecting_drug_use", "Partner injects non-prescribed drugs", 25),
    IraQuestion("chemsex_3m", "Chemsex in the last 3 months", 20),
    IraQuestion("high_prevalence_region_partner",
                "Partner from a high HIV-prevalence region", 10),
    IraQuestion("non_prescribed_injection_3m",
                "Non-prescribed injection (e.g. steroids) in the last 3 months", 25),
)

_IRA_INDEX = {question.code: question for question in IRA_QUESTIONS}
IRA_MAX_SCORE = sum(question.points for question in IRA_QUESTIONS)
# Score bands: (minimum score, band, deferral days from last exposure).
_IRA_BANDS = ((60, "defer_extended", 182), (30, "defer_standard", 90),
              (10, "enhanced_testing", 0), (0, "standard", 0))


@dataclass(frozen=True)
class IraResult:
    """Exact IRA outcome: integer score, fraction of maximum, band.

    ``deferral_days`` is 0 when the score accepts (standard or
    enhanced testing), a positive window from the last exposure when
    it defers, and None when a permanent answer was given.
    """

    score: int
    max_score: int
    score_fraction: Fraction
    band: str
    contributing: tuple[str, ...]
    deferral_days: int | None


def score_ira(answers: tuple[str, ...]) -> IraResult:
    """Score the yes-answers; unknown codes refuse, repeats count once."""
    chosen: list[IraQuestion] = []
    for answer in answers:
        cleaned = answer.strip().lower().replace("-", "_").replace(" ", "_")
        question = _IRA_INDEX.get(cleaned)
        if question is None:
            valid = ", ".join(sorted(_IRA_INDEX))
            reject(f"unknown IRA answer {answer!r}; expected one of {valid}",
                   "unknown_ira_answer")
        if question not in chosen:
            chosen.append(question)
    score = sum(question.points for question in chosen)
    band, band_days = next((name, days) for minimum, name, days in _IRA_BANDS
                           if score >= minimum)
    contributing = tuple(question.code for question in sorted(
        chosen, key=lambda question: (-question.points, question.code)))
    if any(question.permanent for question in chosen):
        return IraResult(score, IRA_MAX_SCORE, Fraction(score, IRA_MAX_SCORE),
                         "permanent", contributing, None)
    hard_days = max((question.hard_days or 0 for question in chosen), default=0)
    return IraResult(score, IRA_MAX_SCORE, Fraction(score, IRA_MAX_SCORE), band,
                     contributing, max(band_days, hard_days))


def ira_findings(answers: tuple[str, ...], last_exposure_on: date | None, *,
                 on: date) -> tuple[IraResult, tuple[AdvFinding, ...]]:
    """Score plus the deferral finding that score imposes, if any.

    A deferring score anchors to the last exposure date; without one
    the answer set is incomplete input, not a deferral from today,
    because inventing the anchor would invent the eligible date.
    """
    result = score_ira(answers)
    _require_not_future(last_exposure_on, on, "last_exposure_on")
    if result.deferral_days is None:
        return result, (AdvFinding(
            "ira_injecting_drug_use", "risk_assessment", FindingKind.PERMANENT,
            last_exposure_on, None,
            f"IRA score {result.score}/{result.max_score}; injecting drug use "
            "defers permanently"),)
    if result.deferral_days == 0:
        return result, ()
    if last_exposure_on is None:
        reject(f"IRA score {result.score} defers; give the last exposure date",
               "incomplete_ira_answer")
    finding = _dated("ira_risk_score", "risk_assessment", last_exposure_on,
                     result.deferral_days, on,
                     detail=f"IRA score {result.score}/{result.max_score} "
                     f"({result.band}); {result.deferral_days} days from last "
                     f"exposure {last_exposure_on}")
    return result, (finding,) if finding is not None else ()


class AdvDecisionKind(ParseableEnum):
    ELIGIBLE = "eligible"
    DEFERRED_TEMPORARY = "deferred_temporary"
    DEFERRED_PERMANENT = "deferred_permanent"
    REVIEW_REQUIRED = "review_required"


@dataclass(frozen=True)
class AdvInput:
    """Every advanced-eligibility fact set for one assessment.

    Absent sections mean "nothing to declare" in that area; the IRA
    answer set is the yes-answers only. ``for_platelets`` switches on
    the platelet-only medication windows.
    """

    medications: tuple[MedicationUseAdv, ...] = ()
    travel: tuple[TravelInput, ...] = ()
    body_art: tuple[BodyArtInput, ...] = ()
    reproductive: ReproductiveInput = ReproductiveInput()
    cardio: CardioInput = CardioInput()
    ira_answers: tuple[str, ...] = ()
    last_exposure_on: date | None = None
    for_platelets: bool = False


@dataclass(frozen=True)
class AdvDecision:
    """One judged assessment: decision, earliest date, every finding.

    ``earliest_eligible_on`` is the first date every dated window has
    cleared (the assessment date itself when eligible now); it is
    None when a permanent or open-ended finding means no such date
    can honestly be named. ``reassess_on`` is when to look again:
    the earliest date for a dated deferral, the review date for an
    open-ended one, None when eligible or permanently deferred.
    """

    assessed_on: date
    decision: AdvDecisionKind
    earliest_eligible_on: date | None
    reassess_on: date | None
    findings: tuple[AdvFinding, ...]
    ira: IraResult
    catalogue_version: str = CATALOGUE_VERSION

    @property
    def eligible(self) -> bool:
        return self.decision is AdvDecisionKind.ELIGIBLE

    @property
    def permanent(self) -> bool:
        return self.decision is AdvDecisionKind.DEFERRED_PERMANENT

    @property
    def finding_codes(self) -> tuple[str, ...]:
        return tuple(finding.code for finding in self.findings)

    def category_counts(self) -> tuple[tuple[str, int], ...]:
        """Finding counts per category, in first-appearance order."""
        counts: dict[str, int] = {}
        for finding in self.findings:
            counts[finding.category] = counts.get(finding.category, 0) + 1
        return tuple(counts.items())


def assess_adv(entry: AdvInput, *, on: date) -> AdvDecision:
    """Judge every area together; the latest window governs.

    Findings never stop at the first failure: staff see the full
    picture and the donor is not sent away repeatedly for one reason
    at a time. Validation refusals from any area abort the whole
    assessment (exit 2 at the CLI), because a misread form must not
    produce a half-judged decision.
    """
    ira, ira_result_findings = ira_findings(entry.ira_answers, entry.last_exposure_on,
                                            on=on)
    findings = (
        medication_findings(entry.medications, on=on, for_platelets=entry.for_platelets)
        + travel_findings(entry.travel, on=on)
        + body_art_findings(entry.body_art, on=on)
        + reproductive_findings(entry.reproductive, on=on)
        + cardio_findings(entry.cardio, on=on)
        + ira_result_findings)
    dated = [finding.eligible_on for finding in findings
             if finding.eligible_on is not None]
    if any(finding.kind is FindingKind.PERMANENT for finding in findings):
        return AdvDecision(on, AdvDecisionKind.DEFERRED_PERMANENT, None, None,
                           findings, ira)
    if any(finding.kind is FindingKind.OPEN_ENDED for finding in findings):
        review = max([on + timedelta(days=REVIEW_DAYS), *dated])
        return AdvDecision(on, AdvDecisionKind.REVIEW_REQUIRED, None, review,
                           findings, ira)
    if dated:
        earliest = max(dated)
        return AdvDecision(on, AdvDecisionKind.DEFERRED_TEMPORARY, earliest,
                           earliest, findings, ira)
    return AdvDecision(on, AdvDecisionKind.ELIGIBLE, on, None, findings, ira)
