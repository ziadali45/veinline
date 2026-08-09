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

from dataclasses import dataclass
from datetime import date, datetime

from veinline.failures import reject
from veinline.records import Noted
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
