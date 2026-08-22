"""EQA schemes, distributions, samples, and participant results.

Split from veinline.eqa, which keeps scoring, performance, and
corrective-action links and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from veinline import validation
from veinline.failures import reject
from veinline.lab_qc import require_qc_decimal
from veinline.records import Noted
from veinline.timeutil import require_aware

MAX_DISTRIBUTIONS_PER_YEAR = 52


def _require_positive_sd(assigned_sd: Decimal) -> Decimal:
    checked = require_qc_decimal(assigned_sd, "assigned_sd")
    if checked <= 0:
        reject("assigned_sd must be positive; a zero SD scores nothing",
               "assigned_sd_not_positive")
    return checked

class EqaDiscipline(validation.ParseableEnum):
    BLOOD_GROUPING = "blood_grouping"
    INFECTIOUS_SCREENING = "infectious_screening"
    HAEMATOLOGY = "haematology"
    COAGULATION = "coagulation"
    COMPONENT_QUALITY = "component_quality"

    @classmethod
    def parse(cls, text: str) -> EqaDiscipline:
        return validation.parse_enum(cls, text, field="discipline")


@dataclass(frozen=True)
class EqaScheme(Noted):
    """Enrolment with one external provider for one discipline."""

    scheme_id: str
    name: str
    provider: str
    discipline: EqaDiscipline
    distributions_per_year: int
    enrolled_on: date


def validate_scheme(scheme: EqaScheme) -> EqaScheme:
    if not 1 <= scheme.distributions_per_year <= MAX_DISTRIBUTIONS_PER_YEAR:
        reject("distributions_per_year must be between 1 and "
               f"{MAX_DISTRIBUTIONS_PER_YEAR}", "distributions_per_year_out_of_range")
    return validation.cleaned_record(
        scheme, scheme_id=validation.require_identifier, name=validation.require_text,
        provider=validation.require_text)


class DistributionStatus(validation.ParseableEnum):
    PLANNED = "planned"
    OPEN = "open"
    SUBMITTED = "submitted"
    EVALUATED = "evaluated"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> DistributionStatus:
        return validation.parse_enum(cls, text, field="distribution_status")


# A round is planned, opened when the samples arrive, submitted once
# results go back to the provider, evaluated when assigned values
# land, and closed after review. Cancelling is only possible before
# submission: once results are with the provider the round happened,
# however unwelcome its scores turn out to be.
DISTRIBUTION_TRANSITIONS: dict[DistributionStatus, frozenset[DistributionStatus]] = {
    DistributionStatus.PLANNED: frozenset(
        {DistributionStatus.OPEN, DistributionStatus.CANCELLED}),
    DistributionStatus.OPEN: frozenset(
        {DistributionStatus.SUBMITTED, DistributionStatus.CANCELLED}),
    DistributionStatus.SUBMITTED: frozenset({DistributionStatus.EVALUATED}),
    DistributionStatus.EVALUATED: frozenset({DistributionStatus.CLOSED}),
    DistributionStatus.CLOSED: frozenset(),
    DistributionStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True)
class EqaDistribution(Noted):
    """One round of a scheme: samples issued, a closing date to meet."""

    distribution_id: str
    scheme_id: str
    reference: str
    issued_on: date
    closes_on: date
    status: DistributionStatus = DistributionStatus.PLANNED

    def transition_to(self, target: DistributionStatus) -> EqaDistribution:
        return validation.transitioned(self, target, DISTRIBUTION_TRANSITIONS,
                            entity="distribution")

    def is_overdue(self, on: date) -> bool:
        """Still unsubmitted past the provider's closing date."""
        return self.status in (DistributionStatus.PLANNED, DistributionStatus.OPEN) \
            and self.closes_on < on


def validate_distribution(distribution: EqaDistribution) -> EqaDistribution:
    if distribution.closes_on < distribution.issued_on:
        reject("closes_on cannot be before issued_on", "closes_before_issued")
    return validation.cleaned_record(
        distribution, distribution_id=validation.require_identifier,
        scheme_id=validation.require_identifier, reference=validation.require_text)


@dataclass(frozen=True)
class EqaSample(Noted):
    """One blind sample in a distribution, for one analyte.

    ``assigned_value``/``assigned_sd`` are the provider's consensus
    or reference value and the SD for proficiency assessment; both
    stay ``None`` until evaluation reveals them, and are then always
    recorded together.
    """

    sample_id: str
    distribution_id: str
    analyte: str
    unit: str
    assigned_value: Decimal | None = None
    assigned_sd: Decimal | None = None

    @property
    def is_assigned(self) -> bool:
        return self.assigned_value is not None


def validate_sample(sample: EqaSample) -> EqaSample:
    if (sample.assigned_value is None) != (sample.assigned_sd is None):
        reject("assigned value and assigned SD are recorded together or not at all",
               "assigned_pair_incomplete")
    assigned = sd = None
    if sample.assigned_value is not None and sample.assigned_sd is not None:
        assigned = require_qc_decimal(sample.assigned_value, "assigned_value")
        sd = _require_positive_sd(sample.assigned_sd)
    return validation.cleaned_record(
        sample, sample_id=validation.require_identifier,
        distribution_id=validation.require_identifier, analyte=validation.require_identifier,
        unit=validation.require_text, assigned_value=assigned, assigned_sd=sd)


@dataclass(frozen=True)
class ParticipantResult(Noted):
    """One participant's measured value for one sample."""

    result_id: str
    distribution_id: str
    sample_id: str
    participant_id: str
    value: Decimal
    method: str
    reported_at: datetime
    reported_by: str


def validate_result(result: ParticipantResult) -> ParticipantResult:
    require_aware(result.reported_at, message="reported_at must carry a timezone")
    return replace(result, result_id=validation.require_identifier(result.result_id, "result_id"),
                   distribution_id=validation.require_identifier(result.distribution_id,
                                                      "distribution_id"),
                   sample_id=validation.require_identifier(result.sample_id, "sample_id"),
                   participant_id=validation.require_identifier(
                       result.participant_id, "participant_id"),
                   value=require_qc_decimal(result.value, "value"),
                   method=validation.require_text(result.method, "method"),
                   reported_by=validation.require_text(result.reported_by, "reported_by"),
                   notes=result.notes.strip())


