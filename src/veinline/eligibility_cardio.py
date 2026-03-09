"""Cardiovascular criteria for advanced donor eligibility.

Today's vitals judged against accepted ranges, plus declared history
from a catalogue of permanent, temporary, and open-ended conditions.
Split out of ``eligibility_adv``, which re-exports these names.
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
from veinline.validation import require_int_range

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
            findings.append(open_ended_finding(
                code, "cardiovascular",
                f"blood pressure {systolic}/{diastolic} mmHg outside accepted "
                f"{SYSTOLIC_ACCEPT[0]}-{SYSTOLIC_ACCEPT[1]}/"
                f"{DIASTOLIC_ACCEPT[0]}-{DIASTOLIC_ACCEPT[1]}; medical review"))
    if entry.pulse_bpm is not None:
        require_int_range(entry.pulse_bpm, "pulse_bpm", minimum=30, maximum=200,
                          code="implausible_pulse")
        minimum = ATHLETE_PULSE_MINIMUM if entry.athlete else PULSE_ACCEPT[0]
        if not minimum <= entry.pulse_bpm <= PULSE_ACCEPT[1]:
            findings.append(open_ended_finding(
                "pulse_out_of_range", "cardiovascular",
                f"pulse {entry.pulse_bpm} bpm outside accepted "
                f"{minimum}-{PULSE_ACCEPT[1]}; medical review"))
    return findings


def cardio_findings(entry: CardioInput, *, on: date) -> tuple[AdvFinding, ...]:
    """Cardiovascular deferrals from vitals and declared history."""
    require_not_future(entry.last_event_on, on, "last_event_on")
    findings = _cardio_vital_findings(entry)
    for code in sorted(set(entry.history)):
        cleaned = clean_code(code)
        kind, days, wording = catalogue_entry(
            _CARDIO_HISTORY, code, "cardiovascular history", "unknown_cardio_history")
        if kind is FindingKind.TEMPORARY:
            if entry.last_event_on is None or days is None:
                reject(f"{cleaned} needs the date it occurred",
                       "incomplete_cardio_history")
            finding = dated_finding(f"cardio_{cleaned}", "cardiovascular",
                             entry.last_event_on, days, on,
                             detail=f"{wording} on {entry.last_event_on}; "
                             f"{days}-day deferral")
            collect_finding(findings, finding)
        else:
            findings.append(AdvFinding(f"cardio_{cleaned}", "cardiovascular", kind,
                                       entry.last_event_on, None, wording))
    return tuple(findings)
