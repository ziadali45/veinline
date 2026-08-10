"""Post-donation information: the donor rings back after giving.

A donor who develops symptoms, starts a medicine, remembers a risk,
travels, is vaccinated, or tests positive elsewhere after donating
must be able to tell the service, and the service must act on the
components from that donation before they reach a patient -- or
reach the hospital and recipient-lookback process when they already
have. This area is that intake and quarantine side only: recipient
lookback and adverse-reaction haemovigilance live in their own
areas, and a deferral here is a recommendation to the eligibility
area, never an override of it. Each category carries a risk window:
onset on or before the donation always implicates the unit, and
onset up to the window's last day after donation still does.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, cleaned_record, require_identifier, require_text


class PdiCategory(ParseableEnum):
    ILLNESS = "illness"
    MEDICATION_STARTED = "medication_started"
    RISK_BEHAVIOUR = "risk_behaviour"
    TRAVEL = "travel"
    VACCINATION = "vaccination"
    POSITIVE_TEST_ELSEWHERE = "positive_test_elsewhere"
    OTHER = "other"

    @property
    def window_days(self) -> int:
        """Last day after donation whose onset still implicates units."""
        return _WINDOW_DAYS[self]

    @property
    def deferral_days(self) -> int | None:
        """Recommended temporary deferral; None means permanent."""
        return _DEFERRAL_DAYS[self]


# Windows are policy, stated once: a short incubation for illness and
# a medicine started soon after (which may mark illness at donation),
# a month for travel and vaccination exposures, and a full window
# period for a disclosed risk or a positive test elsewhere.
_WINDOW_DAYS = {
    PdiCategory.ILLNESS: 14,
    PdiCategory.MEDICATION_STARTED: 7,
    PdiCategory.RISK_BEHAVIOUR: 90,
    PdiCategory.TRAVEL: 28,
    PdiCategory.VACCINATION: 28,
    PdiCategory.POSITIVE_TEST_ELSEWHERE: 90,
    PdiCategory.OTHER: 14,
}
_DEFERRAL_DAYS: dict[PdiCategory, int | None] = {
    PdiCategory.ILLNESS: 14,
    PdiCategory.MEDICATION_STARTED: 28,
    PdiCategory.RISK_BEHAVIOUR: 90,
    PdiCategory.TRAVEL: 28,
    PdiCategory.VACCINATION: 28,
    PdiCategory.POSITIVE_TEST_ELSEWHERE: None,
    PdiCategory.OTHER: 14,
}


class ReporterChannel(ParseableEnum):
    PHONE = "phone"
    EMAIL = "email"
    IN_PERSON = "in_person"
    WEB_FORM = "web_form"
    LETTER = "letter"
    CLINICIAN = "clinician"


class CaseStatus(ParseableEnum):
    RECEIVED = "received"
    TRIAGED = "triaged"
    ACTIONED = "actioned"
    CLOSED = "closed"


class ComponentState(ParseableEnum):
    """Where one component from the donation stands at triage."""

    IN_STOCK = "in_stock"
    ISSUED = "issued"
    TRANSFUSED = "transfused"
    EXPIRED = "expired"
    DISCARDED = "discarded"


class Disposition(ParseableEnum):
    QUARANTINE = "quarantine"
    HOSPITAL_RECALL_NOTICE = "hospital_recall_notice"
    RECIPIENT_LOOKBACK_REFERRAL = "recipient_lookback_referral"
    NO_ACTION = "no_action"


# The disposition matrix for a report inside its risk window: hold
# what the service still holds, recall what a hospital holds, refer
# what a patient already received, and record -- never chase -- what
# is already gone.
_TRIGGERED = {
    ComponentState.IN_STOCK: Disposition.QUARANTINE,
    ComponentState.ISSUED: Disposition.HOSPITAL_RECALL_NOTICE,
    ComponentState.TRANSFUSED: Disposition.RECIPIENT_LOOKBACK_REFERRAL,
    ComponentState.EXPIRED: Disposition.NO_ACTION,
    ComponentState.DISCARDED: Disposition.NO_ACTION,
}
_TERMINAL = frozenset({ComponentState.EXPIRED, ComponentState.DISCARDED})


@dataclass(frozen=True)
class PdiReport(Noted):
    """One donor-initiated report against one donation."""

    report_id: str
    donor_id: str
    donation_id: str
    donated_on: date
    reported_at: datetime
    onset_on: date
    category: PdiCategory
    details: str
    channel: ReporterChannel
    status: CaseStatus = CaseStatus.RECEIVED
    triaged_at: datetime | None = None
    actioned_at: datetime | None = None
    closed_at: datetime | None = None
    actor: str = ""

    @property
    def onset_days_after_donation(self) -> int:
        """Negative when the onset predates the donation."""
        return (self.onset_on - self.donated_on).days

    @property
    def within_window(self) -> bool:
        return self.onset_days_after_donation <= self.category.window_days


def validate_report(report: PdiReport) -> PdiReport:
    require_aware(report.reported_at)
    if report.donated_on > report.reported_at.date():
        reject("donation date is after the report", "pdi_donation_after_report")
    if report.onset_on > report.reported_at.date():
        reject("onset date is after the report", "pdi_onset_after_report")
    for stamp in (report.triaged_at, report.actioned_at, report.closed_at):
        if stamp is not None:
            require_aware(stamp)
    return cleaned_record(
        report, report_id=require_identifier, donor_id=require_identifier,
        donation_id=require_identifier,
        details=(require_text, "details"))


@dataclass(frozen=True)
class AffectedComponent:
    """One component from the donation, passed in as data.

    ``hospital_id`` names where an issued or transfused component
    went so a recall notice can be addressed; it is never a
    recipient reference and never reaches the donor's letter.
    """

    unit_id: str
    state: ComponentState
    hospital_id: str = ""


@dataclass(frozen=True)
class ComponentDisposition:
    """The decided fate of one affected component."""

    unit_id: str
    state: ComponentState
    disposition: Disposition
    reason: str
    hospital_id: str = ""

    @property
    def needs_action(self) -> bool:
        return self.disposition is not Disposition.NO_ACTION


class DeferralKind(ParseableEnum):
    NONE = "none"
    TEMPORARY = "temporary"
    PERMANENT = "permanent"


@dataclass(frozen=True)
class DeferralRecommendation:
    """Advice for the eligibility area; it decides, this recommends."""

    kind: DeferralKind
    days: int | None
    until: date | None
    reason: str


def deferral_recommendation(report: PdiReport) -> DeferralRecommendation:
    """Derive the donor deferral this report argues for.

    A positive test elsewhere recommends permanent deferral pending
    the testing area's confirmatory pathway. Every other category
    defers temporarily from onset, even when the components needed
    no action: travel after donating does not implicate the unit,
    but it does defer the next donation. ``other`` outside its
    window recommends nothing, because nothing is known to defer
    for.
    """
    checked = validate_report(report)
    if checked.category is PdiCategory.POSITIVE_TEST_ELSEWHERE:
        return DeferralRecommendation(
            DeferralKind.PERMANENT, None, None, "positive_test_elsewhere")
    if checked.category is PdiCategory.OTHER and not checked.within_window:
        return DeferralRecommendation(DeferralKind.NONE, None, None, "outside_window")
    days = checked.category.deferral_days
    assert days is not None  # only a positive test defers permanently
    return DeferralRecommendation(
        DeferralKind.TEMPORARY, days, checked.onset_on + timedelta(days=days),
        checked.category.value)


@dataclass(frozen=True)
class PdiAssessment(Reasoned):
    """Whether the report implicates components, and what each needs."""

    triggered: bool
    window_days: int
    onset_days_after_donation: int
    dispositions: tuple[ComponentDisposition, ...]
    deferral: DeferralRecommendation

    @property
    def needs_action(self) -> bool:
        return any(item.needs_action for item in self.dispositions)

    @property
    def has_transfused(self) -> bool:
        return any(item.disposition is Disposition.RECIPIENT_LOOKBACK_REFERRAL
                   for item in self.dispositions)

    def count(self, disposition: Disposition) -> int:
        return sum(item.disposition is disposition for item in self.dispositions)


def _disposition(report: PdiReport, component: AffectedComponent) -> ComponentDisposition:
    unit_id = require_identifier(component.unit_id, "unit_id")
    hospital = component.hospital_id.strip()
    if component.state in (ComponentState.ISSUED, ComponentState.TRANSFUSED) and not hospital:
        reject(f"unit {unit_id} is {component.state.value} but names no hospital",
               "pdi_hospital_required")
    if not report.within_window:
        return ComponentDisposition(unit_id, component.state, Disposition.NO_ACTION,
                                    "outside_risk_window", hospital)
    disposition = _TRIGGERED[component.state]
    reason = ("already_terminal" if component.state in _TERMINAL
              else f"within_{report.category.value}_window")
    return ComponentDisposition(unit_id, component.state, disposition, reason, hospital)


def assess(report: PdiReport,
           components: tuple[AffectedComponent, ...]) -> PdiAssessment:
    """Judge one report against its donation's components.

    Pure: the caller supplies component states as data, so the
    matrix is exact and testable without a database.
    """
    checked = validate_report(report)
    seen: set[str] = set()
    dispositions: list[ComponentDisposition] = []
    for component in components:
        decided = _disposition(checked, component)
        if decided.unit_id in seen:
            reject(f"unit {decided.unit_id} listed twice", "pdi_duplicate_unit")
        seen.add(decided.unit_id)
        dispositions.append(decided)
    reasons: list[str] = []
    if checked.within_window:
        reasons.append("within_risk_window")
        if checked.onset_days_after_donation < 0:
            reasons.append("onset_before_donation")
    else:
        reasons.append("outside_risk_window")
    if not dispositions:
        reasons.append("no_components_from_donation")
    return PdiAssessment(
        triggered=checked.within_window, window_days=checked.category.window_days,
        onset_days_after_donation=checked.onset_days_after_donation,
        dispositions=tuple(dispositions),
        deferral=deferral_recommendation(checked), reason_codes=tuple(reasons))


_NEXT_STATUS = {
    CaseStatus.RECEIVED: CaseStatus.TRIAGED,
    CaseStatus.TRIAGED: CaseStatus.ACTIONED,
    CaseStatus.ACTIONED: CaseStatus.CLOSED,
}


def transition(report: PdiReport, to: CaseStatus, *, at: datetime) -> PdiReport:
    """Move a case one stage: received -> triaged -> actioned -> closed.

    Stages cannot be skipped or revisited, and a stage timestamp
    cannot precede the report or the stage before it: the SLA
    verdicts below read these stamps, so they must be honest.
    """
    checked = validate_report(report)
    require_aware(at)
    if _NEXT_STATUS.get(checked.status) is not to:
        reject(f"case {checked.report_id} is {checked.status.value}, "
               f"cannot become {to.value}", "invalid_pdi_transition")
    previous = (checked.closed_at or checked.actioned_at or checked.triaged_at
                or checked.reported_at)
    if at < previous:
        reject("stage time precedes the previous stage", "pdi_stage_before_previous")
    if to is CaseStatus.TRIAGED:
        return replace(checked, status=to, triaged_at=at)
    if to is CaseStatus.ACTIONED:
        return replace(checked, status=to, actioned_at=at)
    return replace(checked, status=to, closed_at=at)


_SATURDAY = 5  # weekday() of the first non-working day


def add_working_days(start: date, days: int) -> date:
    """``start`` plus ``days`` Monday-to-Friday working days."""
    current, remaining = start, days
    while remaining:
        current += timedelta(days=1)
        if current.weekday() < _SATURDAY:
            remaining -= 1
    return current


@dataclass(frozen=True)
class SlaVerdict(Reasoned):
    """Deadlines for one case and whether each was or is breached."""

    triage_deadline: date
    hospital_notice_deadline: date | None
    triage_breached: bool
    hospital_notice_breached: bool

    @property
    def breached(self) -> bool:
        return self.triage_breached or self.hospital_notice_breached


def sla_verdict(report: PdiReport, assessment: PdiAssessment, *,
                as_of: datetime) -> SlaVerdict:
    """Judge the case against its deadlines as of ``as_of``.

    Triage is due within one working day of the report. When a
    component was already transfused, the hospital notice is due
    the same calendar day the donor reported -- a weekend does not
    wait. A stage completed late breaches forever; a stage still
    pending breaches once its deadline has passed.
    """
    checked = validate_report(report)
    require_aware(as_of)
    if as_of < checked.reported_at:
        reject("as-of time precedes the report", "pdi_as_of_before_report")
    triage_deadline = add_working_days(checked.reported_at.date(), 1)
    notice_deadline = (checked.reported_at.date()
                       if assessment.has_transfused else None)
    triage_breached = (checked.triaged_at or as_of).date() > triage_deadline
    notice_breached = bool(
        notice_deadline is not None
        and (checked.actioned_at or as_of).date() > notice_deadline)
    reasons = tuple(code for code, breached in (
        ("triage_sla_breached", triage_breached),
        ("hospital_notice_sla_breached", notice_breached)) if breached)
    return SlaVerdict(triage_deadline=triage_deadline,
                      hospital_notice_deadline=notice_deadline,
                      triage_breached=triage_breached,
                      hospital_notice_breached=notice_breached,
                      reason_codes=reasons)


@dataclass(frozen=True)
class ComponentAction(Noted):
    """One stored disposition, mirroring ``pdi_component_actions``."""

    action_id: str
    report_id: str
    unit_id: str
    component_state: ComponentState
    disposition: Disposition
    reason: str
    hospital_id: str = ""
    actor: str = ""


class LetterTemplate(ParseableEnum):
    DEFERRAL = "deferral"
    TEST_RESULT_REFERRAL = "test_result_referral"
    THANK_YOU_NO_ACTION = "thank_you_no_action"


class NotificationChannel(ParseableEnum):
    LETTER = "letter"
    EMAIL = "email"
    PHONE = "phone"
    TEXT = "text"
    IN_PERSON = "in_person"


@dataclass(frozen=True)
class DonorNotification(Noted):
    """One recorded dispatch of a donor letter, by channel and date."""

    notification_id: str
    report_id: str
    donor_id: str
    template: LetterTemplate
    channel: NotificationChannel
    dispatched_on: date
    actor: str = ""


def select_template(report: PdiReport, assessment: PdiAssessment) -> LetterTemplate:
    """The letter this outcome calls for, exactly one of three."""
    if report.category is PdiCategory.POSITIVE_TEST_ELSEWHERE:
        return LetterTemplate.TEST_RESULT_REFERRAL
    if assessment.deferral.kind is DeferralKind.NONE:
        return LetterTemplate.THANK_YOU_NO_ACTION
    return LetterTemplate.DEFERRAL


_CATEGORY_WORDS = {
    PdiCategory.ILLNESS: "an illness",
    PdiCategory.MEDICATION_STARTED: "a medicine you started",
    PdiCategory.RISK_BEHAVIOUR: "something you told us in confidence",
    PdiCategory.TRAVEL: "travel you told us about",
    PdiCategory.VACCINATION: "a vaccination",
    PdiCategory.POSITIVE_TEST_ELSEWHERE: "a test result from elsewhere",
    PdiCategory.OTHER: "the information you gave us",
}


def render_letter(report: PdiReport, assessment: PdiAssessment) -> str:
    """Render the donor's letter for the selected template.

    The letter speaks only about the donor: their donation date,
    what they reported in general words, and what it means for
    their next donation. It never names a hospital, a component,
    or another patient, and never quotes the report details back.
    """
    checked = validate_report(report)
    template = select_template(checked, assessment)
    lines = [
        f"Dear donor {checked.donor_id},",
        "",
        f"Thank you for contacting us about {_CATEGORY_WORDS[checked.category]} "
        f"after your donation on {checked.donated_on.isoformat()}.",
    ]
    if template is LetterTemplate.TEST_RESULT_REFERRAL:
        lines.append("Please contact the donor centre so we can arrange "
                     "confirmatory testing and talk through what this means. "
                     "Please do not donate again until we have spoken.")
    elif template is LetterTemplate.DEFERRAL:
        deferral = assessment.deferral
        if deferral.kind is DeferralKind.PERMANENT:
            lines.append("We are sorry, but you should not donate again. "
                         "Please contact the donor centre if you would like "
                         "to discuss this.")
        else:
            lines.append(f"Please wait until {deferral.until} before donating "
                         "again, so that your next donation is safe for "
                         "patients and for you.")
    else:
        lines.append("We have reviewed what you told us and no action is "
                     "needed. You remain welcome to donate as usual.")
    lines += ["", "Thank you for helping us keep patients safe."]
    return "\n".join(lines) + "\n"


def validate_notification(notification: DonorNotification, report: PdiReport,
                          assessment: PdiAssessment) -> DonorNotification:
    """Refuse a dispatch that is early, misaddressed, or wrong-template."""
    checked = validate_report(report)
    if notification.report_id.strip() != checked.report_id:
        reject("notification names a different report", "pdi_notification_report_mismatch")
    if notification.donor_id.strip() != checked.donor_id:
        reject("notification names a different donor", "pdi_notification_donor_mismatch")
    if notification.dispatched_on < checked.reported_at.date():
        reject("notification dispatched before the report",
               "pdi_notification_before_report")
    if notification.template is not select_template(checked, assessment):
        reject(f"template {notification.template.value} does not match the outcome",
               "pdi_notification_template_mismatch")
    return cleaned_record(notification, notification_id=require_identifier,
                          report_id=require_identifier, donor_id=require_identifier)
