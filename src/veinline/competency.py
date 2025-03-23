"""Staff training and competency: who may do what, and until when.

A competency definition names a skill in one operational area, how it
is assessed, and how many months a competent assessment stays valid.
Staff records link a person to the operator (audit actor) name they
work under, training records ledger the teaching, and assessments
record an assessor's verdict with its evidence. Competency is never
stored as a flag on the staff row: standing is derived from the
latest assessment on or before the date in question, so an expired
assessment stops authorising work by itself and history stays intact
when somebody is reassessed.

Renewal arithmetic is calendar months, clamped at month end: assessed
on 31 January with one month's validity, renewal falls due on
28 February (29th in a leap year). The due date is the last day the
assessment still counts, matching how equipment due dates are read;
the day after, the holder is expired until reassessed.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date

from veinline.failures import reject
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text


class CompetencyArea(ParseableEnum):
    COLLECTION = "collection"
    TESTING = "testing"
    COMPONENTS = "components"
    INVENTORY = "inventory"
    DISPATCH = "dispatch"
    CLINICAL = "clinical"


class AssessmentMethod(ParseableEnum):
    OBSERVATION = "observation"
    EXAMINATION = "examination"
    SIMULATION = "simulation"
    PORTFOLIO = "portfolio"


class AssessmentOutcome(ParseableEnum):
    COMPETENT = "competent"
    NOT_YET = "not_yet"


def add_months(day: date, months: int) -> date:
    """``day`` shifted by whole calendar months, clamped at month end."""
    if months < 0:
        reject("months to add must not be negative", "invalid_months")
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    last_day = monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last_day))


@dataclass(frozen=True)
class CompetencyDefinition:
    """One assessable skill: its area, method, and validity window."""

    competency_id: str
    title: str
    area: CompetencyArea
    method: AssessmentMethod
    validity_months: int


def validate_definition(definition: CompetencyDefinition) -> CompetencyDefinition:
    """Return a normalised definition; validity is one month to five years.

    Shorter than a month is a shift briefing, not a competency, and
    longer than five years outlives the procedures it certifies, so
    both ends are refused rather than quietly stored.
    """
    require_int_range(definition.validity_months, "validity_months", minimum=1, maximum=60)
    return replace(definition,
        competency_id=require_identifier(definition.competency_id, "competency_id"),
        title=require_text(definition.title, "title"))


@dataclass(frozen=True)
class StaffMember:
    """One person, linked to the operator name their work is audited under."""

    staff_id: str
    operator_name: str
    full_name: str
    job_title: str = ""
    active: bool = True


def validate_staff_member(member: StaffMember) -> StaffMember:
    """Return a normalised staff record; the operator link is mandatory.

    Without the operator name an authorisation check could never tie
    a competency back to the actor on a mutation, which is the whole
    point of keeping the record.
    """
    return replace(member,
        staff_id=require_identifier(member.staff_id, "staff_id"),
        operator_name=require_text(member.operator_name, "operator_name"),
        full_name=require_text(member.full_name, "full_name"),
        job_title=member.job_title.strip())


@dataclass(frozen=True)
class TrainingRecord:
    """One episode of teaching toward a competency, before assessment."""

    training_id: str
    staff_id: str
    competency_id: str
    trained_on: date
    trainer: str
    notes: str = ""


def _subject_ids(staff_id: str, competency_id: str) -> tuple[str, str]:
    """Validated (staff, competency) pair both ledger records carry."""
    return (require_identifier(staff_id, "staff_id"),
            require_identifier(competency_id, "competency_id"))


def validate_training(record: TrainingRecord) -> TrainingRecord:
    """Return a normalised training record naming who taught it."""
    staff_id, competency_id = _subject_ids(record.staff_id, record.competency_id)
    return replace(record, staff_id=staff_id, competency_id=competency_id,
        training_id=require_identifier(record.training_id, "training_id"),
        trainer=require_text(record.trainer, "trainer"), notes=record.notes.strip())


@dataclass(frozen=True)
class CompetencyAssessment:
    """One assessor's verdict on one person for one competency."""

    assessment_id: str
    staff_id: str
    competency_id: str
    assessed_on: date
    assessor: str
    outcome: AssessmentOutcome
    evidence: str
    notes: str = ""


def validate_assessment(assessment: CompetencyAssessment) -> CompetencyAssessment:
    """Return a normalised assessment; evidence is not optional.

    A bare "competent" with nothing behind it cannot be audited, so
    the observation notes, exam reference, or portfolio item the
    verdict rests on must be recorded with it, either way it went.
    """
    staff_id, competency_id = _subject_ids(assessment.staff_id, assessment.competency_id)
    return replace(assessment, staff_id=staff_id, competency_id=competency_id,
        assessment_id=require_identifier(assessment.assessment_id, "assessment_id"),
        assessor=require_text(assessment.assessor, "assessor"),
        evidence=require_text(assessment.evidence, "evidence"), notes=assessment.notes.strip())


def renewal_due(definition: CompetencyDefinition, assessment: CompetencyAssessment) -> date:
    """Last day a competent assessment still counts; see module notes."""
    return add_months(assessment.assessed_on, definition.validity_months)


class StandingStatus(ParseableEnum):
    COMPETENT = "competent"
    DUE_SOON = "due_soon"
    EXPIRED = "expired"
    NOT_YET = "not_yet"
    AWAITING_ASSESSMENT = "awaiting_assessment"
    UNTRAINED = "untrained"

    @property
    def is_current(self) -> bool:
        """Still authorises work today, even if renewal is close."""
        return self in (StandingStatus.COMPETENT, StandingStatus.DUE_SOON)


@dataclass(frozen=True)
class Standing:
    """One person's derived position for one competency on one date."""

    staff_id: str
    operator_name: str
    competency_id: str
    area: CompetencyArea
    status: StandingStatus
    renewal_due: date | None = None
    assessed_on: date | None = None
    assessment_id: str | None = None
    days_overdue: int = 0
    days_until_due: int | None = None


def _latest_assessment(
    assessments: tuple[CompetencyAssessment, ...], staff_id: str, competency_id: str, on: date,
) -> CompetencyAssessment | None:
    """Newest verdict in force on ``on``; future verdicts do not count yet.

    Two verdicts on the same day conflict with no order between them,
    so the cautious one wins: a same-day ``not_yet`` stands until a
    later assessment replaces it.
    """
    seen = [item for item in assessments if item.staff_id == staff_id
            and item.competency_id == competency_id and item.assessed_on <= on]
    if not seen:
        return None
    return max(seen, key=lambda item: (item.assessed_on,
                                       item.outcome is AssessmentOutcome.NOT_YET,
                                       item.assessment_id))


def standing_for(
    member: StaffMember, definition: CompetencyDefinition,
    trainings: tuple[TrainingRecord, ...], assessments: tuple[CompetencyAssessment, ...],
    on: date, *, within_days: int = 30,
) -> Standing:
    """Derive one matrix cell as of ``on``.

    ``within_days`` is the renewal-warning window: a competent holder
    whose due date falls inside it (today included) reads
    ``due_soon`` but stays current. Somebody trained but never
    assessed is ``awaiting_assessment`` and counts days since their
    latest training; somebody never trained is simply ``untrained``,
    because not every competency is required of every person.
    """
    if within_days < 0:
        reject("within_days must not be negative", "invalid_within_days")
    base = Standing(member.staff_id, member.operator_name, definition.competency_id,
                    definition.area, StandingStatus.UNTRAINED)
    latest = _latest_assessment(assessments, member.staff_id, definition.competency_id, on)
    if latest is None:
        taught = [item.trained_on for item in trainings if item.staff_id == member.staff_id
                  and item.competency_id == definition.competency_id and item.trained_on <= on]
        if not taught:
            return base
        return replace(base, status=StandingStatus.AWAITING_ASSESSMENT,
                       days_overdue=(on - max(taught)).days)
    seen = replace(base, assessed_on=latest.assessed_on, assessment_id=latest.assessment_id)
    if latest.outcome is AssessmentOutcome.NOT_YET:
        return replace(seen, status=StandingStatus.NOT_YET,
                       days_overdue=(on - latest.assessed_on).days)
    due = renewal_due(definition, latest)
    if on > due:
        return replace(seen, status=StandingStatus.EXPIRED, renewal_due=due,
                       days_overdue=(on - due).days, days_until_due=(due - on).days)
    status = (StandingStatus.DUE_SOON if (due - on).days <= within_days
              else StandingStatus.COMPETENT)
    return replace(seen, status=status, renewal_due=due, days_until_due=(due - on).days)


@dataclass(frozen=True)
class MatrixRow:
    """One staff member across every definition, in definition order."""

    staff_id: str
    operator_name: str
    full_name: str
    cells: tuple[Standing, ...]
    current_count: int
    total_count: int


@dataclass(frozen=True)
class TrainingMatrix:
    """The whole grid on one date, with status and per-area counts."""

    on: date
    within_days: int
    rows: tuple[MatrixRow, ...]
    counts: dict[str, int]
    by_area: dict[str, dict[str, int]]


@dataclass(frozen=True)
class CompetencyLedger:
    """The four record sets every derived answer reads, in one bundle."""

    staff: tuple[StaffMember, ...]
    definitions: tuple[CompetencyDefinition, ...]
    trainings: tuple[TrainingRecord, ...]
    assessments: tuple[CompetencyAssessment, ...]


def build_matrix(ledger: CompetencyLedger, on: date, *, within_days: int = 30) -> TrainingMatrix:
    """Staff by competency grid; rows by operator name, cells by area then id."""
    ordered = tuple(sorted(ledger.definitions,
                           key=lambda item: (item.area.value, item.competency_id)))
    rows = []
    counts = {status.value: 0 for status in StandingStatus}
    by_area: dict[str, dict[str, int]] = {}
    for member in sorted(ledger.staff, key=lambda item: item.operator_name):
        cells = tuple(standing_for(member, definition, ledger.trainings, ledger.assessments, on,
                                   within_days=within_days) for definition in ordered)
        for cell in cells:
            counts[cell.status.value] += 1
            area_counts = by_area.setdefault(cell.area.value, {"current": 0, "total": 0})
            area_counts["total"] += 1
            area_counts["current"] += int(cell.status.is_current)
        rows.append(MatrixRow(member.staff_id, member.operator_name, member.full_name, cells,
                              sum(cell.status.is_current for cell in cells), len(cells)))
    return TrainingMatrix(on, within_days, tuple(rows), counts, by_area)


# Chase order for the renewal report: lapsed holders first (they were
# authorised and no longer are), then failed verdicts, then people
# still waiting for a first assessment, then renewals coming due.
_CHASE_RANK = {StandingStatus.EXPIRED: 0, StandingStatus.NOT_YET: 1,
               StandingStatus.AWAITING_ASSESSMENT: 2, StandingStatus.DUE_SOON: 3}


def renewal_report(
    ledger: CompetencyLedger, on: date, *, within_days: int = 30,
) -> tuple[Standing, ...]:
    """Everything to chase on ``on``, worst first; untrained cells excluded.

    A cell is chased only once the person has started on that
    competency (trained or assessed), so defining a new competency
    does not put the whole service on the overdue list overnight.
    """
    matrix = build_matrix(ledger, on, within_days=within_days)
    chased = [cell for row in matrix.rows for cell in row.cells if cell.status in _CHASE_RANK]
    return tuple(sorted(chased, key=lambda cell: (
        _CHASE_RANK[cell.status],
        -cell.days_overdue if cell.status is not StandingStatus.DUE_SOON
        else (cell.days_until_due or 0),
        cell.operator_name, cell.competency_id)))


@dataclass(frozen=True)
class Authorisation:
    """Whether an actor may work in an area on a date, and why not."""

    operator_name: str
    area: CompetencyArea
    on: date
    authorised: bool
    reason_codes: tuple[str, ...]
    standings: tuple[Standing, ...]


def authorise(
    member: StaffMember | None, operator_name: str, area: CompetencyArea,
    ledger: CompetencyLedger, on: date,
) -> Authorisation:
    """Area authorisation verdict for one operator name.

    Definitions in an area are its requirements: the actor must be
    currently competent (``due_soon`` still counts) in every one of
    them. An unknown or inactive staff record, or an area with no
    definitions at all, authorises nobody — silence is not consent.
    Reason codes name the blocking competency, e.g. ``expired:COMP-1``.
    """
    required = tuple(item for item in ledger.definitions if item.area is area)
    if member is None:
        return Authorisation(operator_name, area, on, False, ("unknown_staff",), ())
    standings = tuple(standing_for(member, item, ledger.trainings, ledger.assessments, on)
                      for item in sorted(required, key=lambda item: item.competency_id))
    reasons = [f"{cell.status.value}:{cell.competency_id}"
               for cell in standings if not cell.status.is_current]
    if not member.active:
        reasons.insert(0, "staff_inactive")
    if not required:
        reasons.append("no_competency_defined")
    return Authorisation(operator_name, area, on, not reasons, tuple(reasons), standings)
