"""Persistence for pathogen reduction treatments and quality checks.

A treatment is recorded once per unit, in one transaction with its
audit rows and the unit's capped expiry, so the stored expiry can
never disagree with the treatment that capped it. Quality checks
hang off the treatment; the latest check decides release together
with the unit's status and expiry, all derived at read time by
``veinline.pathogen`` rather than stored as a verdict that could
drift from the limits.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.component_records import UNIT_COLUMNS, ComponentRepository
from veinline.components import ComponentUnit
from veinline.failures import block
from veinline.pathogen import (
    PathogenTreatment,
    PrtMethod,
    QualityCheck,
    QualityVerdict,
    ReleaseAssessment,
    assess_release,
    build_treatment,
    evaluate_quality_check,
    validate_quality_check,
)
from veinline.records import from_row
from veinline.repository import chosen
from veinline.timeutil import format_datetime


@dataclass(frozen=True)
class UnitPathogenDetail:
    """One unit with its treatment, latest check, and release verdict."""

    unit: ComponentUnit
    treatment: PathogenTreatment | None
    latest_check: QualityCheck | None
    assessment: ReleaseAssessment

    @property
    def verdict(self) -> QualityVerdict | None:
        return self.assessment.verdict


@dataclass(frozen=True)
class PathogenSummary:
    """Treatments and quality outcomes across the service, exact."""

    total_treatments: int
    by_method: dict[str, int]
    by_component: dict[str, int]
    quality_checks: int
    checks_passed: int
    checks_failed: int
    treatments_without_check: int
    mean_yield_loss_percent: Fraction | None
    max_haemolysis_percent: Fraction | None
    expiry_capped: int
    releasable: int


# Bound JSON array membership, as component preparation spells it.
_IN_JSON_EACH = " IN (SELECT value FROM json_each(?))"


def _counts(values: Iterable[str]) -> dict[str, int]:
    return dict(Counter(values))


class PathogenStore(ComponentRepository):
    """PRT treatments and their quality checks against one database."""

    def treat(self, treatment_id: str, unit_id: str, method: PrtMethod, *,
              volume_ml: int | None, illumination_minutes: Fraction, treated_at: datetime,
              notes: str = "", actor: str) -> UnitPathogenDetail:
        """Record one treatment and cap the unit expiry, atomically."""
        with self._write(actor, treated_at) as treater:
            unit = self._fetch(unit_id)
            self._require_new("pathogen_treatments", treatment_id, "duplicate_treatment")
            if self.treatment_for_unit(unit_id) is not None:
                block(f"unit {unit_id} is already treated", "already_treated")
            treatment = build_treatment(
                treatment_id, unit, method,
                volume_ml=unit.volume_ml if volume_ml is None else volume_ml,
                illumination_minutes=illumination_minutes, treated_at=treated_at,
                treated_by=treater, notes=notes)
            self._insert("pathogen_treatments", treatment)
            self._update("component_units", unit_id,
                         {"expires_at": format_datetime(treatment.expiry_after)})
            detail = (f"{method.value} {treatment.volume_ml}ml dose {treatment.dose_umol}umol"
                      f" expiry {treatment.expiry_before.isoformat()}"
                      f" -> {treatment.expiry_after.isoformat()}")
            self._audit_event(treater, "pathogen_treatment.record", treatment_id, detail)
            self._audit_unit(treater, "pathogen_treatment.applied", unit_id, detail)
        return self.detail(unit_id, treated_at)

    def treatment_for_unit(self, unit_id: str) -> PathogenTreatment | None:
        row = self._query_one("SELECT * FROM pathogen_treatments WHERE unit_id = ?", (unit_id,))
        return from_row(PathogenTreatment, row) if row is not None else None

    def list_treatments(self, *, method: PrtMethod | None = None,
                        component_type: ComponentType | None = None, limit: int = 100,
                        offset: int = 0) -> tuple[PathogenTreatment, ...]:
        filters: dict[str, object] = {"method": method, "component_type": component_type}
        return self._page("pathogen_treatments", filters, "treated_at, treatment_id",
                          PathogenTreatment, limit=limit, offset=offset)

    def record_quality_check(self, check_id: str, unit_id: str, *, checked_at: datetime,
                             pre_platelet_yield: Fraction | None = None,
                             post_platelet_yield: Fraction | None = None,
                             haemolysis_percent: Fraction | None = None, notes: str = "",
                             actor: str) -> UnitPathogenDetail:
        """Record one post-treatment quality check for a treated unit."""
        with self._write(actor, checked_at) as checker:
            unit = self._fetch(unit_id)
            treatment = self.treatment_for_unit(unit_id)
            if treatment is None:
                block(f"unit {unit_id} has no pathogen treatment to check", "no_treatment")
            if checked_at < treatment.treated_at:
                block("quality check cannot precede the treatment", "check_before_treatment")
            check = validate_quality_check(
                QualityCheck(check_id, treatment.treatment_id, checked_at, checker,
                             pre_platelet_yield, post_platelet_yield, haemolysis_percent, notes),
                unit.component_type)
            self._require_new("pathogen_quality_checks", check_id, "duplicate_quality_check")
            self._insert("pathogen_quality_checks", check)
            verdict = evaluate_quality_check(check)
            outcome = "passed" if verdict.passed else f"failed: {', '.join(verdict.reason_codes)}"
            self._audit_event(checker, "pathogen_quality_check.record", check_id,
                              f"{unit_id} {treatment.method.value} {outcome}")
        return self.detail(unit_id, checked_at)

    def list_checks(self, unit_id: str) -> tuple[QualityCheck, ...]:
        """Every quality check for one unit, in recorded order."""
        self._fetch(unit_id)
        rows = self._query(
            "SELECT checks.* FROM pathogen_quality_checks checks"
            " JOIN pathogen_treatments treatments"
            " ON treatments.treatment_id = checks.treatment_id"
            " WHERE treatments.unit_id = ? ORDER BY checks.checked_at, checks.check_id",
            (unit_id,))
        return tuple(from_row(QualityCheck, row) for row in rows)

    def _latest_check(self, treatment_id: str) -> QualityCheck | None:
        row = self._query_one(
            "SELECT * FROM pathogen_quality_checks WHERE treatment_id = ?"
            " ORDER BY checked_at DESC, check_id DESC LIMIT 1", (treatment_id,))
        return from_row(QualityCheck, row) if row is not None else None

    def detail(self, unit_id: str, at: datetime) -> UnitPathogenDetail:
        """One unit's treatment state and release assessment at ``at``."""
        unit = self._fetch(unit_id)
        treatment = self.treatment_for_unit(unit_id)
        latest = self._latest_check(treatment.treatment_id) if treatment is not None else None
        return UnitPathogenDetail(unit, treatment, latest,
                                  assess_release(unit, treatment, latest, at))

    def summary(self, *, method: PrtMethod | None = None,
                component_type: ComponentType | None = None,
                at: datetime) -> PathogenSummary:
        """Aggregate treatments, check outcomes, and releasable units.

        Yield-loss and haemolysis aggregates cover every recorded
        check in scope; releasability judges each treatment on its
        latest check and the unit's current status and expiry.
        """
        conditions = chosen([("method = ?", method.value if method else None),
                             ("component_type = ?",
                              component_type.value if component_type else None)])
        where = f" WHERE {' AND '.join(condition for condition, _ in conditions)}" \
            if conditions else ""
        bound = tuple(value for _, value in conditions)
        treatments = [from_row(PathogenTreatment, row) for row in self._query(
            f"SELECT * FROM pathogen_treatments{where} ORDER BY treated_at, treatment_id",
            bound)]
        checks = self._checks_for(treatments)
        verdicts = [evaluate_quality_check(check) for check in checks]
        losses = [check.yield_loss_percent for check in checks
                  if check.yield_loss_percent is not None]
        haemolysis = [check.haemolysis_percent for check in checks
                      if check.haemolysis_percent is not None]
        latest = self._latest_by_treatment(checks)
        units = self._units_for(treatments)
        releasable = sum(
            assess_release(units[treatment.unit_id], treatment,
                           latest.get(treatment.treatment_id), at).eligible
            for treatment in treatments)
        return PathogenSummary(
            total_treatments=len(treatments),
            by_method=_counts(treatment.method.value for treatment in treatments),
            by_component=_counts(treatment.component_type.value for treatment in treatments),
            quality_checks=len(checks),
            checks_passed=sum(verdict.passed for verdict in verdicts),
            checks_failed=sum(not verdict.passed for verdict in verdicts),
            treatments_without_check=sum(treatment.treatment_id not in latest
                                         for treatment in treatments),
            mean_yield_loss_percent=sum(losses, Fraction(0)) / len(losses) if losses else None,
            max_haemolysis_percent=max(haemolysis) if haemolysis else None,
            expiry_capped=sum(treatment.expiry_after < treatment.expiry_before
                              for treatment in treatments),
            releasable=releasable)

    def _checks_for(self, treatments: list[PathogenTreatment]) -> list[QualityCheck]:
        if not treatments:
            return []
        rows = self._query(
            "SELECT * FROM pathogen_quality_checks WHERE treatment_id" + _IN_JSON_EACH +
            " ORDER BY checked_at, check_id",
            (json.dumps([treatment.treatment_id for treatment in treatments]),))
        return [from_row(QualityCheck, row) for row in rows]

    @staticmethod
    def _latest_by_treatment(checks: list[QualityCheck]) -> dict[str, QualityCheck]:
        # Checks arrive in recorded order, so the last write per
        # treatment is its latest check.
        return {check.treatment_id: check for check in checks}

    def _units_for(self, treatments: list[PathogenTreatment]) -> dict[str, ComponentUnit]:
        if not treatments:
            return {}
        rows = self._query(
            f"SELECT {UNIT_COLUMNS} FROM component_units WHERE unit_id" + _IN_JSON_EACH,
            (json.dumps([treatment.unit_id for treatment in treatments]),))
        return {str(row["unit_id"]): from_row(ComponentUnit, row) for row in rows}
