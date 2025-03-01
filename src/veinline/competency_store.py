"""Persistence for competency definitions, staff, training, assessments.

Every mutation carries the acting operator for the audit trail and
commits with its audit row in one transaction, like every other
area. Standing, matrix, and authorisation answers are derived from
the ledgered training and assessment rows on each read; nothing
caches a "competent" flag that could outlive its assessment.
"""

from __future__ import annotations

from datetime import date

from veinline.competency import (
    Authorisation,
    CompetencyArea,
    CompetencyAssessment,
    CompetencyDefinition,
    CompetencyLedger,
    StaffMember,
    Standing,
    TrainingMatrix,
    TrainingRecord,
    authorise,
    build_matrix,
    renewal_report,
    validate_assessment,
    validate_definition,
    validate_staff_member,
    validate_training,
)
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now


class CompetencyStore(Repository):
    """Competency ledger over a shared store; one transaction per mutation."""

    def define_competency(
        self, definition: CompetencyDefinition, *, actor: str,
    ) -> CompetencyDefinition:
        """Register a definition; one title per area, however cased."""
        checked = validate_definition(definition)
        with self._write(actor) as definer:
            self._require_new("competency_definitions", checked.competency_id,
                              "duplicate_competency")
            clash = self._exists(
                "SELECT 1 FROM competency_definitions WHERE area = ? AND lower(title) = lower(?)",
                (checked.area.value, checked.title))
            if clash:
                block(f"a {checked.area.value} competency titled {checked.title!r} exists",
                      "duplicate_competency_title")
            self._insert("competency_definitions", checked)
            detail = (f"{checked.title} ({checked.area.value}, {checked.method.value},"
                      f" valid {checked.validity_months} months)")
            self._audit(definer, "competency.define", "competency_definition",
                        checked.competency_id, detail)
        return self.get_definition(checked.competency_id)

    def get_definition(self, competency_id: str) -> CompetencyDefinition:
        return self._get("competency_definitions", competency_id.strip(),
                         "competency_not_found", CompetencyDefinition)

    def list_definitions(
        self, *, area: CompetencyArea | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[CompetencyDefinition, ...]:
        return self._page("competency_definitions", {"area": area},
                          "area, competency_id", CompetencyDefinition, limit=limit, offset=offset)

    def add_staff(self, member: StaffMember, *, actor: str) -> StaffMember:
        """Register a person; one staff record per operator name.

        The operator name is the join to the audit trail, so a second
        record claiming it would make authorisation checks ambiguous
        about whose assessments count.
        """
        checked = validate_staff_member(member)
        with self._write(actor) as enroller:
            self._require_new("staff_members", checked.staff_id, "duplicate_staff")
            if self.find_staff_by_operator(checked.operator_name) is not None:
                block(f"operator {checked.operator_name} already has a staff record",
                      "duplicate_operator_name")
            self._insert("staff_members", checked)
            detail = f"{checked.full_name} works as {checked.operator_name}"
            if checked.job_title:
                detail += f" ({checked.job_title})"
            self._audit(enroller, "staff.add", "staff_member", checked.staff_id, detail)
        return self.get_staff(checked.staff_id)

    def get_staff(self, staff_id: str) -> StaffMember:
        return self._get("staff_members", staff_id.strip(), "staff_not_found", StaffMember)

    def find_staff_by_operator(self, operator_name: str) -> StaffMember | None:
        row = self._query_one("SELECT * FROM staff_members WHERE operator_name = ?",
                              (operator_name.strip(),))
        return None if row is None else from_row(StaffMember, row)

    def list_staff(
        self, *, limit: int = 100, offset: int = 0,
    ) -> tuple[StaffMember, ...]:
        return self._page("staff_members", {}, "operator_name", StaffMember, limit=limit,
                          offset=offset)

    def _subject_pair(
        self, staff_id: str, competency_id: str,
    ) -> tuple[StaffMember, CompetencyDefinition]:
        """Resolve a ledger record's person and skill, or refuse not-found."""
        return self.get_staff(staff_id), self.get_definition(competency_id)

    def _has_training(
        self, member: StaffMember, definition: CompetencyDefinition, comparison: str, day: date,
    ) -> bool:
        """Training on (``=``) or on/before (``<=``) a day; comparison is a literal."""
        return self._exists(
            "SELECT 1 FROM training_records WHERE staff_id = ? AND competency_id = ?"
            f" AND trained_on {comparison} ?",
            (member.staff_id, definition.competency_id, day.isoformat()))

    def record_training(self, record: TrainingRecord, *, actor: str) -> TrainingRecord:
        """Ledger teaching; the same person, skill, and day once only."""
        checked = validate_training(record)
        with self._write(actor) as recorder:
            member, definition = self._subject_pair(checked.staff_id, checked.competency_id)
            self._require_new("training_records", checked.training_id, "duplicate_training")
            if self._has_training(member, definition, "=", checked.trained_on):
                block(f"{member.operator_name} already trained in {definition.competency_id}"
                      f" on {checked.trained_on.isoformat()}", "duplicate_training_day")
            self._insert("training_records", checked)
            detail = (f"{member.operator_name} trained in {definition.title}"
                      f" by {checked.trainer} on {checked.trained_on.isoformat()}")
            self._audit(recorder, "training.record", "training_record",
                        checked.training_id, detail)
        return checked

    def record_assessment(
        self, assessment: CompetencyAssessment, *, actor: str,
    ) -> CompetencyAssessment:
        """Ledger a verdict; nobody assesses themselves, training comes first.

        The assessor is named separately from the recording actor so a
        quality officer can file somebody else's assessment, but the
        assessor may not be the person being assessed. A verdict with
        no earlier training on record is refused: assessment confirms
        teaching, it does not replace it.
        """
        checked = validate_assessment(assessment)
        with self._write(actor) as filer:
            member, definition = self._subject_pair(checked.staff_id, checked.competency_id)
            self._require_new("competency_assessments", checked.assessment_id,
                              "duplicate_assessment")
            if checked.assessor == member.operator_name:
                block(f"{member.operator_name} cannot assess their own competency",
                      "self_assessment")
            if not self._has_training(member, definition, "<=", checked.assessed_on):
                block(f"{member.operator_name} has no {definition.competency_id} training"
                      f" on or before {checked.assessed_on.isoformat()}",
                      "training_required_before_assessment")
            self._insert("competency_assessments", checked)
            detail = (f"{member.operator_name} {checked.outcome.value} in {definition.title}"
                      f" by {checked.assessor} on {checked.assessed_on.isoformat()}:"
                      f" {checked.evidence}")
            self._audit(filer, "assessment.record", "competency_assessment",
                        checked.assessment_id, detail)
        return checked

    def list_training(
        self, *, staff_id: str | None = None, limit: int = 1000, offset: int = 0,
    ) -> tuple[TrainingRecord, ...]:
        return self._page("training_records", {"staff_id": staff_id}, "trained_on, training_id",
                          TrainingRecord, limit=limit, offset=offset)

    def list_assessments(self, *, staff_id: str | None = None, limit: int = 1000,
                         offset: int = 0) -> tuple[CompetencyAssessment, ...]:
        return self._page("competency_assessments", {"staff_id": staff_id},
                          "assessed_on, assessment_id", CompetencyAssessment, limit=limit,
                          offset=offset)

    def _ledger(self, area: CompetencyArea | None) -> CompetencyLedger:
        return CompetencyLedger(self.list_staff(limit=1000),
                                self.list_definitions(area=area, limit=1000),
                                self.list_training(), self.list_assessments())

    def matrix(
        self, on: date, *, within_days: int = 30, area: CompetencyArea | None = None,
    ) -> TrainingMatrix:
        """Training matrix summary as of ``on``, optionally one area only."""
        return build_matrix(self._ledger(area), on, within_days=within_days)

    def overdue(self, on: date, *, within_days: int = 30) -> tuple[Standing, ...]:
        """Expired, not-yet, awaiting, and due-soon cells, worst first."""
        return renewal_report(self._ledger(None), on, within_days=within_days)

    def check_actor(self, operator_name: str, area: CompetencyArea, on: date) -> Authorisation:
        """Authorisation verdict for an audit actor name in one area.

        This is the query half of the documented hook: it answers
        without refusing, so callers (the ``competency check``
        command today, a future enforcement point tomorrow) decide
        what a negative verdict means for them. Existing CLI role
        enforcement is deliberately untouched by this area.
        """
        member = self.find_staff_by_operator(operator_name)
        ledger = CompetencyLedger(
            (member,) if member else (), self.list_definitions(limit=1000),
            self.list_training(staff_id=member.staff_id) if member else (),
            self.list_assessments(staff_id=member.staff_id) if member else ())
        return authorise(member, operator_name.strip(), area, ledger, on)

    def require_competent(
        self, actor: str, area: CompetencyArea, on: date | None = None,
    ) -> Authorisation:
        """Refuse (exit 1, ``not_competent``) unless ``actor`` may work in ``area``.

        The enforcement hook, ready to wire into a command area when
        the service decides competency gates mutations; nothing calls
        it yet, so registering definitions changes no existing
        command's behaviour.
        """
        verdict = self.check_actor(actor, area, on or utc_now().date())
        if not verdict.authorised:
            block(f"actor {verdict.operator_name} is not currently competent for"
                  f" {area.value}: {', '.join(verdict.reason_codes)}", "not_competent")
        return verdict
