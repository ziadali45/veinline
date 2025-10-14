"""Red-cell exchange planning for sickle-cell patients.

A plan answers, before a machine is booked, how much donor red-cell
volume must replace how much of the patient's own cells to bring
haemoglobin S (HbS) down to target without raising haematocrit into
hyperviscosity. Patient blood volume is Nadler's height/weight/sex
formula, not a flat ml/kg rule, and every derived volume is an exact
``Fraction``: the fraction of patient cells remaining (FCR) follows
from the HbS and haematocrit targets, donor red cells retained are
the target red-cell volume less the patient cells left, and the
projected post-exchange HbS is that identity read backwards.

The plan is a net-replacement calculation. A continuous-exchange
machine also removes some donor cells it has just infused, so the
whole-blood volume it processes is recorded on the session and the
session is judged on measured post-exchange HbS and haematocrit,
never on processed volume alone. Iron is accounted on the same net
basis: exchange removes iron with the patient's cells, which is why
a haematocrit-neutral exchange is iron-neutral where a top-up
transfusion of the same donor volume is not.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from veinline import validation
from veinline.blood import BloodGroup, red_cell_compatible
from veinline.donors import Sex
from veinline.failures import reject
from veinline.orders import normalise_antigens
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, parse_weight_grams, require_int_range

MIN_HEIGHT_CM, MAX_HEIGHT_CM = 120, 220
MIN_WEIGHT_GRAMS, MAX_WEIGHT_GRAMS = 30_000, 200_000
MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT = Fraction(3, 20), Fraction(2, 5)
MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT = Fraction(1, 5), Fraction(33, 100)
MAX_HAEMATOCRIT_RISE = Fraction(1, 10)
MIN_INITIAL_HBS, MIN_TARGET_HBS, MAX_TARGET_HBS = Fraction(3, 10), Fraction(1, 20), Fraction(1, 2)
MIN_UNIT_VOLUME_ML, MAX_UNIT_VOLUME_ML = 220, 320
UNIT_HAEMATOCRIT_RANGE = (Fraction(1, 2), Fraction(7, 10))
MAX_UNITS, MAX_UNIT_AGE_DAYS = 24, 35
# Red cells carry about 340 g/l haemoglobin and haemoglobin 3.47 mg
# iron per gram, so one millilitre of red cells holds ~1.18 mg iron.
IRON_MG_PER_ML_RBC = Fraction(59, 50)
# Post-exchange haematocrit may land this far either side of target
# before the session counts as missing its haematocrit aim.
HAEMATOCRIT_BAND = Fraction(1, 50)

# Nadler coefficients (litres): a*height(m)^3 + b*weight(kg) + c.
_NADLER = {Sex.MALE: (Fraction(3669, 10000), Fraction(3219, 100000), Fraction(6041, 10000)),
           Sex.FEMALE: (Fraction(3561, 10000), Fraction(3308, 100000), Fraction(1833, 10000))}


class ExchangeIndication(ParseableEnum):
    ACUTE_CHEST = "acute_chest"
    STROKE = "stroke"
    PRE_OPERATIVE = "pre_operative"
    CHRONIC_PROGRAMME = "chronic_programme"
    PRIAPISM = "priapism"
    MULTIORGAN_FAILURE = "multiorgan_failure"
    OTHER = "other"


class MatchLevel(ParseableEnum):
    """Prophylactic phenotype matching every donor unit must meet."""

    RH_KELL = "rh_kell"
    EXTENDED = "extended"

    @property
    def antigens(self) -> tuple[str, ...]:
        return _MATCH_ANTIGENS[self]


_MATCH_ANTIGENS = {
    MatchLevel.RH_KELL: ("C", "c", "E", "e", "K"),
    MatchLevel.EXTENDED: ("C", "c", "E", "e", "K", "Fya", "Fyb", "Jka", "Jkb", "S", "s"),
}


def _fraction_range(value: Fraction, field: str, low: Fraction, high: Fraction) -> Fraction:
    if not low <= value <= high:
        reject(f"{field} {value} outside {low}..{high}", f"{field}_out_of_range")
    return value


def _parse_decimal(text: str, field: str) -> Fraction:
    try:
        return Fraction(Decimal(text.strip()))
    except (InvalidOperation, ValueError):
        reject(f"{field} {text!r} is not a decimal number", f"bad_{field}")


def parse_exchange_weight_kg(text: str) -> int:
    """Exact kilograms to whole grams within the exchange range."""
    return parse_weight_grams(text, minimum=MIN_WEIGHT_GRAMS, maximum=MAX_WEIGHT_GRAMS,
                              outside="exchange range")


def parse_haematocrit(text: str, field: str) -> Fraction:
    # Wide enough for donor-unit haematocrit; plan/session validation
    # narrows patient and post-exchange values to their own ranges.
    return _fraction_range(_parse_decimal(text, field), field,
                           Fraction(1, 10), Fraction(7, 10))


def parse_hbs_percent(text: str, field: str) -> Fraction:
    """HbS spelled as a percent (``85`` or ``82.5``) to an exact share."""
    return _fraction_range(_parse_decimal(text, field) / 100, field,
                           Fraction(1, 100), Fraction(1))


def parse_antigen_list(text: str | None) -> tuple[str, ...]:
    """Comma-separated antigen names, in clinical reporting order."""
    if not text:
        return ()
    known = normalise_antigens(tuple(text.split(",")))
    return tuple(name for name in ANTIGEN_ORDER if name in known)


def nadler_blood_volume_ml(sex: Sex, height_cm: int, weight_grams: int) -> Fraction:
    """Patient blood volume by Nadler, exact to the fraction of a ml."""
    if sex not in _NADLER:
        reject("Nadler blood volume needs sex male or female", "nadler_sex_required")
    require_int_range(height_cm, "height_cm", minimum=MIN_HEIGHT_CM, maximum=MAX_HEIGHT_CM,
                      message=f"height {height_cm}cm outside exchange range")
    require_int_range(weight_grams, "weight_grams", minimum=MIN_WEIGHT_GRAMS,
                      maximum=MAX_WEIGHT_GRAMS,
                      message=f"weight {weight_grams}g outside exchange range")
    cubic, per_kg, constant = _NADLER[sex]
    height_m = Fraction(height_cm, 100)
    litres = cubic * height_m ** 3 + per_kg * Fraction(weight_grams, 1000) + constant
    return litres * 1000


def fraction_remaining(initial_hbs: Fraction, target_hbs: Fraction,
                       initial_haematocrit: Fraction,
                       target_haematocrit: Fraction) -> Fraction:
    """Share of the patient's own red cells that may remain.

    Post-exchange HbS is the remaining patient haemoglobin over all
    haemoglobin present; at equal mean cell haemoglobin that is
    ``initial_hbs * FCR * initial_haematocrit / target_haematocrit``,
    so the FCR meeting the HbS target is that identity solved for it.
    Raising haematocrit dilutes HbS, so it allows a higher FCR.
    """
    remaining = target_hbs / initial_hbs * target_haematocrit / initial_haematocrit
    if remaining >= 1:
        reject(f"targets leave fraction remaining {remaining}, no exchange needed",
               "fraction_remaining_not_below_one")
    return remaining


def projected_hbs(initial_hbs: Fraction, remaining: Fraction,
                  initial_haematocrit: Fraction, post_haematocrit: Fraction) -> Fraction:
    """Exact post-exchange HbS share for a given fraction remaining."""
    return initial_hbs * remaining * initial_haematocrit / post_haematocrit


# Identifier and trailing fields shared by the records below, defined
# once so the field spelling cannot drift between plan and session.
@dataclass(frozen=True)
class _PlanRef:
    plan_id: str


@dataclass(frozen=True)
class _PatientRef:
    patient_ref: str


@dataclass(frozen=True)
class _SessionRef:
    session_id: str


@dataclass(frozen=True)
class _UnitRef:
    unit_id: str


@dataclass(frozen=True, kw_only=True)
class _Noted:
    notes: str = ""


@dataclass(frozen=True, kw_only=True)
class _Reasoned:
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class DonorUnitRequirement:
    """What every unit for one plan must be, besides ABO/Rh suitable."""

    units: int
    sickle_negative: bool
    leucodepleted: bool
    match_level: MatchLevel
    phenotype_match_antigens: tuple[str, ...]
    antibody_negative_antigens: tuple[str, ...]
    max_unit_age_days: int


@dataclass(frozen=True)
class ExchangePlan(_Noted, _PatientRef, _PlanRef):
    """One planned exchange; derived volumes frozen beside the inputs.

    Freezing the exact fractions means a later coefficient or policy
    change never rewrites what a past plan prescribed, and
    ``validate_plan`` can prove the stored arithmetic still agrees
    with the inputs it was derived from.
    """

    indication: ExchangeIndication
    sex: Sex
    height_cm: int
    weight_grams: int
    blood_group: BloodGroup
    initial_haematocrit: Fraction
    target_haematocrit: Fraction
    initial_hbs: Fraction
    target_hbs: Fraction
    fraction_remaining: Fraction
    total_blood_volume_ml: Fraction
    initial_rbc_ml: Fraction
    target_rbc_ml: Fraction
    donor_rbc_ml: Fraction
    donor_unit_volume_ml: int
    donor_unit_haematocrit: Fraction
    units_required: int
    match_level: MatchLevel
    antibody_antigens: tuple[str, ...]
    sickle_negative: bool
    max_unit_age_days: int
    planned_on: date
    created_at: datetime
    created_by: str

    @property
    def patient_rbc_removed_ml(self) -> Fraction:
        return self.initial_rbc_ml * (1 - self.fraction_remaining)

    @property
    def whole_blood_removed_ml(self) -> Fraction:
        """Patient whole blood carrying the removed red cells."""
        return self.total_blood_volume_ml * (1 - self.fraction_remaining)

    @property
    def donor_volume_ml(self) -> Fraction:
        """Donor unit volume (cells plus additive) to infuse, net."""
        return self.donor_rbc_ml / self.donor_unit_haematocrit

    @property
    def unit_rbc_ml(self) -> Fraction:
        return self.donor_unit_volume_ml * self.donor_unit_haematocrit

    @property
    def supplied_rbc_ml(self) -> Fraction:
        return self.units_required * self.unit_rbc_ml

    @property
    def surplus_rbc_ml(self) -> Fraction:
        return self.supplied_rbc_ml - self.donor_rbc_ml

    @property
    def projected_hbs(self) -> Fraction:
        return projected_hbs(self.initial_hbs, self.fraction_remaining,
                             self.initial_haematocrit, self.target_haematocrit)

    @property
    def iron_removed_mg(self) -> Fraction:
        return self.patient_rbc_removed_ml * IRON_MG_PER_ML_RBC

    @property
    def iron_infused_mg(self) -> Fraction:
        return self.donor_rbc_ml * IRON_MG_PER_ML_RBC

    @property
    def net_iron_mg(self) -> Fraction:
        """Iron gained; zero when target haematocrit equals initial."""
        return self.iron_infused_mg - self.iron_removed_mg

    @property
    def requirement(self) -> DonorUnitRequirement:
        return DonorUnitRequirement(
            self.units_required, True, True, self.match_level,
            self.match_level.antigens, self.antibody_antigens, self.max_unit_age_days)


def _check_targets(plan: ExchangePlan) -> None:
    _fraction_range(plan.initial_haematocrit, "initial_haematocrit",
                    MIN_INITIAL_HAEMATOCRIT, MAX_INITIAL_HAEMATOCRIT)
    if plan.target_haematocrit > MAX_TARGET_HAEMATOCRIT:
        reject(f"target haematocrit {plan.target_haematocrit} risks hyperviscosity; "
               f"ceiling is {MAX_TARGET_HAEMATOCRIT}", "target_haematocrit_too_high")
    _fraction_range(plan.target_haematocrit, "target_haematocrit",
                    MIN_TARGET_HAEMATOCRIT, MAX_TARGET_HAEMATOCRIT)
    if plan.target_haematocrit - plan.initial_haematocrit > MAX_HAEMATOCRIT_RISE:
        reject("target haematocrit rises more than 0.10 above initial",
               "haematocrit_rise_too_large")
    _fraction_range(plan.initial_hbs, "initial_hbs", MIN_INITIAL_HBS, Fraction(1))
    _fraction_range(plan.target_hbs, "target_hbs", MIN_TARGET_HBS, MAX_TARGET_HBS)
    if plan.target_hbs >= plan.initial_hbs:
        reject("target HbS must be below initial HbS", "target_hbs_not_below_initial")
    _fraction_range(plan.donor_unit_haematocrit, "donor_unit_haematocrit",
                    *UNIT_HAEMATOCRIT_RANGE)
    require_int_range(plan.donor_unit_volume_ml, "donor_unit_volume_ml",
                      minimum=MIN_UNIT_VOLUME_ML, maximum=MAX_UNIT_VOLUME_ML,
                      message=f"donor unit {plan.donor_unit_volume_ml}ml outside range")
    require_int_range(plan.max_unit_age_days, "max_unit_age_days", minimum=1,
                      maximum=MAX_UNIT_AGE_DAYS,
                      message=f"unit age limit {plan.max_unit_age_days}d outside range")
    if not plan.sickle_negative:
        reject("exchange units must be sickle-negative", "sickle_negative_required")
    normalise_antigens(plan.antibody_antigens)


def _derived(plan: ExchangePlan) -> tuple[Fraction, Fraction, Fraction, Fraction, Fraction, int]:
    remaining = fraction_remaining(plan.initial_hbs, plan.target_hbs,
                                   plan.initial_haematocrit, plan.target_haematocrit)
    blood_volume = nadler_blood_volume_ml(plan.sex, plan.height_cm, plan.weight_grams)
    initial_rbc = blood_volume * plan.initial_haematocrit
    target_rbc = blood_volume * plan.target_haematocrit
    donor_rbc = target_rbc - remaining * initial_rbc
    unit_rbc = plan.donor_unit_volume_ml * plan.donor_unit_haematocrit
    units = -(-donor_rbc // unit_rbc)
    if units > MAX_UNITS:
        reject(f"plan needs {units} units, above the {MAX_UNITS} sanity ceiling",
               "units_required_implausible")
    return remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, int(units)


def validate_plan(plan: ExchangePlan) -> ExchangePlan:
    """Normalise a plan, proving its frozen arithmetic from its inputs."""
    require_aware(plan.created_at)
    _check_targets(plan)
    checked = validation.cleaned_record(
        plan, plan_id=validation.require_identifier,
        patient_ref=validation.require_identifier, created_by=validation.require_text,
        antibody_antigens=tuple(name for name in ANTIGEN_ORDER
                                if name in plan.antibody_antigens))
    expected = _derived(checked)
    stored = (checked.fraction_remaining, checked.total_blood_volume_ml,
              checked.initial_rbc_ml, checked.target_rbc_ml, checked.donor_rbc_ml,
              checked.units_required)
    if stored != expected:
        reject(f"plan {checked.plan_id} derived volumes disagree with its inputs",
               "plan_arithmetic_mismatch")
    return checked


def build_plan(plan_id: str, patient_ref: str, *, indication: ExchangeIndication, sex: Sex,
               height_cm: int, weight_grams: int, blood_group: BloodGroup,
               initial_haematocrit: Fraction, target_haematocrit: Fraction,
               initial_hbs: Fraction, target_hbs: Fraction, planned_on: date,
               created_at: datetime, created_by: str,
               donor_unit_volume_ml: int = 280,
               donor_unit_haematocrit: Fraction = Fraction(3, 5),
               match_level: MatchLevel = MatchLevel.RH_KELL,
               antibody_antigens: tuple[str, ...] = (),
               max_unit_age_days: int = 10, notes: str = "") -> ExchangePlan:
    """Plan one exchange from measured inputs; see module docstring."""
    draft = ExchangePlan(plan_id, patient_ref, indication, sex, height_cm, weight_grams,
                         blood_group, initial_haematocrit, target_haematocrit, initial_hbs,
                         target_hbs, Fraction(0), Fraction(0), Fraction(0), Fraction(0),
                         Fraction(0), donor_unit_volume_ml, donor_unit_haematocrit, 0,
                         match_level, antibody_antigens, True, max_unit_age_days,
                         planned_on, created_at, created_by, notes=notes)
    _check_targets(draft)
    remaining, blood_volume, initial_rbc, target_rbc, donor_rbc, units = _derived(draft)
    return validate_plan(replace(draft, fraction_remaining=remaining,
                                 total_blood_volume_ml=blood_volume,
                                 initial_rbc_ml=initial_rbc, target_rbc_ml=target_rbc,
                                 donor_rbc_ml=donor_rbc, units_required=units))


class ExchangeOutcome(ParseableEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"


@dataclass(frozen=True)
class ExchangeSession(_Noted, _PatientRef, _PlanRef, _SessionRef):
    """One performed exchange against a plan, on a named machine.

    ``processed_ml`` is the whole blood the machine processed and
    ``units_used`` the donor units actually given; neither proves
    the target was met. Only the measured post-exchange HbS and
    haematocrit do, and either may be missing when the laboratory
    result is still pending -- the assessment says so rather than
    assuming success.
    """

    machine_id: str
    performed_at: datetime
    units_used: int
    processed_ml: int
    post_haematocrit: Fraction | None
    post_hbs: Fraction | None
    outcome: ExchangeOutcome
    recorded_by: str


def validate_session(session: ExchangeSession) -> ExchangeSession:
    require_aware(session.performed_at)
    require_int_range(session.units_used, "units_used", minimum=0, maximum=MAX_UNITS,
                      message=f"units used {session.units_used} implausible")
    require_int_range(session.processed_ml, "processed_ml", minimum=100, maximum=20_000,
                      message=f"processed {session.processed_ml}ml outside 100..20000")
    if session.post_haematocrit is not None:
        _fraction_range(session.post_haematocrit, "post_haematocrit",
                        Fraction(1, 10), Fraction(1, 2))
    if session.post_hbs is not None:
        _fraction_range(session.post_hbs, "post_hbs", Fraction(1, 100), Fraction(1))
    notes = session.notes.strip()
    if session.outcome is ExchangeOutcome.STOPPED and not notes:
        reject("a stopped exchange requires notes saying why", "outcome_notes_required")
    if session.outcome is ExchangeOutcome.COMPLETED and session.units_used < 1:
        reject("a completed exchange used at least one donor unit", "units_used_required")
    return validation.cleaned_record(
        session, session_id=validation.require_identifier,
        plan_id=validation.require_identifier, patient_ref=validation.require_identifier,
        machine_id=validation.require_identifier, recorded_by=validation.require_text)


@dataclass(frozen=True)
class SessionAssessment(_Reasoned, _SessionRef):
    target_met: bool
    hbs_met: bool | None
    haematocrit_met: bool | None


def _haematocrit_band(plan: ExchangePlan,
                      post: Fraction | None) -> tuple[bool | None, str | None]:
    """Whether measured haematocrit landed within the target band."""
    if post is None:
        return None, "post_haematocrit_missing"
    if post > plan.target_haematocrit + HAEMATOCRIT_BAND:
        return False, "post_haematocrit_above_target_band"
    if post < plan.target_haematocrit - HAEMATOCRIT_BAND:
        return False, "post_haematocrit_below_target_band"
    return True, None


def assess_session(plan: ExchangePlan, session: ExchangeSession) -> SessionAssessment:
    """Judge a session on measured results against its plan's targets."""
    if session.plan_id != plan.plan_id:
        reject(f"session {session.session_id} is for plan {session.plan_id}, "
               f"not {plan.plan_id}", "session_plan_mismatch")
    session_reasons: list[str] = []
    if session.outcome is ExchangeOutcome.STOPPED:
        session_reasons.append("session_stopped")
    hbs_met = None if session.post_hbs is None else session.post_hbs <= plan.target_hbs
    if hbs_met is None:
        session_reasons.append("post_hbs_missing")
    elif not hbs_met:
        session_reasons.append("post_hbs_above_target")
    haematocrit_met, band_reason = _haematocrit_band(plan, session.post_haematocrit)
    if band_reason is not None:
        session_reasons.append(band_reason)
    return SessionAssessment(session.session_id, not session_reasons, hbs_met, haematocrit_met,
                             reason_codes=tuple(session_reasons))


def verdict_text(target_met: bool, reason_codes: tuple[str, ...]) -> str:
    """One wording for a target verdict, in audit rows and CLI alike."""
    return "target met" if target_met else "target not met: " + ", ".join(reason_codes)


@dataclass(frozen=True)
class ExchangeSummary(_Reasoned, _PatientRef):
    """A patient's exchange history: volume, units, iron, attainment."""

    plans: int
    sessions: int
    completed_sessions: int
    stopped_sessions: int
    units_used: int
    donor_rbc_supplied_ml: Fraction
    planned_net_iron_mg: Fraction
    gross_iron_infused_mg: Fraction
    target_met_sessions: int
    latest_post_hbs: Fraction | None
    latest_target_met: bool | None


def summarise(patient_ref: str, plans: tuple[ExchangePlan, ...],
              sessions: tuple[ExchangeSession, ...]) -> ExchangeSummary:
    """Aggregate one patient's plans and sessions, oldest plan first.

    Gross iron infused counts every donor unit actually given;
    planned net iron is the plans' net balance. The gap between
    them is the iron exchange removed, which a top-up programme
    giving the same units would have left in the patient.
    """
    by_plan = {plan.plan_id: plan for plan in plans}
    assessments = [assess_session(by_plan[item.plan_id], item) for item in sessions]
    supplied = sum((item.units_used * by_plan[item.plan_id].unit_rbc_ml
                    for item in sessions), Fraction(0))
    completed = [item for item in sessions if item.outcome is ExchangeOutcome.COMPLETED]
    latest = completed[-1] if completed else None
    latest_assessment = assessments[sessions.index(latest)] if latest is not None else None
    reasons = latest_assessment.reason_codes if latest_assessment else ("no_completed_session",)
    measured = [item.post_hbs for item in sessions if item.post_hbs is not None]
    return ExchangeSummary(
        patient_ref, len(plans), len(sessions), len(completed),
        len(sessions) - len(completed), sum(item.units_used for item in sessions),
        supplied, sum((plan.net_iron_mg for plan in plans), Fraction(0)),
        supplied * IRON_MG_PER_ML_RBC,
        sum(1 for item in assessments if item.target_met),
        measured[-1] if measured else None,
        latest_assessment.target_met if latest_assessment else None,
        reason_codes=reasons)


@dataclass(frozen=True)
class CandidateUnit(_UnitRef):
    """One donor unit offered against a plan's requirement."""

    blood_group: BloodGroup
    sickle_negative: bool
    leucodepleted: bool
    negative_antigens: tuple[str, ...]
    age_days: int
    volume_ml: int
    haematocrit: Fraction


@dataclass(frozen=True)
class UnitSuitability(_Reasoned, _PlanRef, _UnitRef):
    suitable: bool
    required_negative_antigens: tuple[str, ...]
    missing_antigens: tuple[str, ...]
    rbc_ml: Fraction


def check_candidate_unit(plan: ExchangePlan, candidate: CandidateUnit,
                         patient_negative_antigens: tuple[str, ...] | None = None,
                         ) -> UnitSuitability:
    """Judge one offered unit against a plan, reason by reason.

    Phenotype matching means the unit must lack the matched antigens
    the patient lacks, plus every antigen the patient has antibodies
    to. When the patient's own negative antigens are not supplied,
    the strict reading applies: the unit must lack every matched
    antigen. An antigen merely untyped on the unit is missing, never
    assumed negative.
    """
    validation.require_identifier(candidate.unit_id, "unit_id")
    require_int_range(candidate.age_days, "age_days", minimum=0, maximum=42,
                      message=f"unit age {candidate.age_days}d outside 0..42")
    require_int_range(candidate.volume_ml, "volume_ml", minimum=MIN_UNIT_VOLUME_ML,
                      maximum=MAX_UNIT_VOLUME_ML,
                      message=f"unit volume {candidate.volume_ml}ml outside range")
    _fraction_range(candidate.haematocrit, "unit_haematocrit", *UNIT_HAEMATOCRIT_RANGE)
    normalise_antigens(candidate.negative_antigens)
    matched = set(plan.match_level.antigens)
    patient_negative = matched if patient_negative_antigens is None else set(
        normalise_antigens(patient_negative_antigens))
    required = tuple(name for name in ANTIGEN_ORDER
                     if name in (matched & patient_negative)
                     or name in plan.antibody_antigens)
    missing = tuple(name for name in required if name not in candidate.negative_antigens)
    candidate_reasons: list[str] = []
    if not red_cell_compatible(candidate.blood_group, plan.blood_group):
        candidate_reasons.append("blood_group_incompatible")
    if not candidate.sickle_negative:
        candidate_reasons.append("not_sickle_negative")
    if not candidate.leucodepleted:
        candidate_reasons.append("not_leucodepleted")
    if missing:
        candidate_reasons.append("phenotype_not_matched")
    if candidate.age_days > plan.max_unit_age_days:
        candidate_reasons.append("unit_too_old")
    return UnitSuitability(candidate.unit_id, plan.plan_id, not candidate_reasons,
                           required, missing,
                           candidate.volume_ml * candidate.haematocrit,
                           reason_codes=tuple(candidate_reasons))
