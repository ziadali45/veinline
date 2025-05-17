"""External quality assessment (EQA / proficiency testing).

An external provider enrols the service in a scheme and periodically
issues a distribution: blind samples whose assigned values are only
revealed when the round is evaluated. The laboratory measures each
sample as it would a patient sample, submits its participant result,
and is scored against the assigned value with the scheme's standard
deviation for proficiency assessment::

    z = (participant result - assigned value) / assigned SD

Numbers are exact, as in internal QC: assigned values, SDs, and
results are ``Decimal`` and the z-score is the exact ``Fraction``
those decimals define, so a result sitting exactly on the |z| = 2 or
|z| = 3 boundary is classified by arithmetic, not float luck.
Classification follows the usual proficiency-testing bands:
|z| <= 2 satisfactory, 2 < |z| <= 3 questionable, |z| > 3
unsatisfactory. A questionable or unsatisfactory result is expected
to be answered through the quality system, so poor results can be
linked to a nonconformance and/or CAPA action (see
``veinline.quality``); cumulative performance across distributions,
including persistent poor performance, is summarised here too.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from veinline.failures import reject
from veinline.lab_qc import require_qc_decimal
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    ensure_transition,
    parse_enum,
    require_identifier,
    require_text,
)

# Classification band edges in SD units; both edges belong to the
# better band (exactly 2 is satisfactory, exactly 3 questionable).
SATISFACTORY_LIMIT = 2
QUESTIONABLE_LIMIT = 3
MAX_DISTRIBUTIONS_PER_YEAR = 52


class EqaDiscipline(ParseableEnum):
    BLOOD_GROUPING = "blood_grouping"
    INFECTIOUS_SCREENING = "infectious_screening"
    HAEMATOLOGY = "haematology"
    COAGULATION = "coagulation"
    COMPONENT_QUALITY = "component_quality"

    @classmethod
    def parse(cls, text: str) -> EqaDiscipline:
        return parse_enum(cls, text, field="discipline")


@dataclass(frozen=True)
class EqaScheme:
    """Enrolment with one external provider for one discipline."""

    scheme_id: str
    name: str
    provider: str
    discipline: EqaDiscipline
    distributions_per_year: int
    enrolled_on: date
    notes: str = ""


def validate_scheme(scheme: EqaScheme) -> EqaScheme:
    if not 1 <= scheme.distributions_per_year <= MAX_DISTRIBUTIONS_PER_YEAR:
        reject("distributions_per_year must be between 1 and "
               f"{MAX_DISTRIBUTIONS_PER_YEAR}", "distributions_per_year_out_of_range")
    return replace(scheme, scheme_id=require_identifier(scheme.scheme_id, "scheme_id"),
                   name=require_text(scheme.name, "name"),
                   provider=require_text(scheme.provider, "provider"),
                   notes=scheme.notes.strip())


class DistributionStatus(ParseableEnum):
    PLANNED = "planned"
    OPEN = "open"
    SUBMITTED = "submitted"
    EVALUATED = "evaluated"
    CLOSED = "closed"
    CANCELLED = "cancelled"

    @classmethod
    def parse(cls, text: str) -> DistributionStatus:
        return parse_enum(cls, text, field="distribution_status")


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
class EqaDistribution:
    """One round of a scheme: samples issued, a closing date to meet."""

    distribution_id: str
    scheme_id: str
    reference: str
    issued_on: date
    closes_on: date
    status: DistributionStatus = DistributionStatus.PLANNED
    notes: str = ""

    def transition_to(self, target: DistributionStatus) -> EqaDistribution:
        ensure_transition(self.status, target, DISTRIBUTION_TRANSITIONS,
                          entity="distribution")
        return replace(self, status=target)

    def is_overdue(self, on: date) -> bool:
        """Still unsubmitted past the provider's closing date."""
        return self.status in (DistributionStatus.PLANNED, DistributionStatus.OPEN) \
            and self.closes_on < on


def validate_distribution(distribution: EqaDistribution) -> EqaDistribution:
    if distribution.closes_on < distribution.issued_on:
        reject("closes_on cannot be before issued_on", "closes_before_issued")
    return replace(distribution,
                   distribution_id=require_identifier(distribution.distribution_id,
                                                      "distribution_id"),
                   scheme_id=require_identifier(distribution.scheme_id, "scheme_id"),
                   reference=require_text(distribution.reference, "reference"),
                   notes=distribution.notes.strip())


@dataclass(frozen=True)
class EqaSample:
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
    notes: str = ""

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
        sd = require_qc_decimal(sample.assigned_sd, "assigned_sd")
        if sd <= 0:
            reject("assigned_sd must be positive; a zero SD scores nothing",
                   "assigned_sd_not_positive")
    return replace(sample, sample_id=require_identifier(sample.sample_id, "sample_id"),
                   distribution_id=require_identifier(sample.distribution_id,
                                                      "distribution_id"),
                   analyte=require_identifier(sample.analyte, "analyte"),
                   unit=require_text(sample.unit, "unit"),
                   assigned_value=assigned, assigned_sd=sd, notes=sample.notes.strip())


@dataclass(frozen=True)
class ParticipantResult:
    """One participant's measured value for one sample."""

    result_id: str
    distribution_id: str
    sample_id: str
    participant_id: str
    value: Decimal
    method: str
    reported_at: datetime
    reported_by: str
    notes: str = ""


def validate_result(result: ParticipantResult) -> ParticipantResult:
    require_aware(result.reported_at, message="reported_at must carry a timezone")
    return replace(result, result_id=require_identifier(result.result_id, "result_id"),
                   distribution_id=require_identifier(result.distribution_id,
                                                      "distribution_id"),
                   sample_id=require_identifier(result.sample_id, "sample_id"),
                   participant_id=require_identifier(result.participant_id, "participant_id"),
                   value=require_qc_decimal(result.value, "value"),
                   method=require_text(result.method, "method"),
                   reported_by=require_text(result.reported_by, "reported_by"),
                   notes=result.notes.strip())

