"""Persistence for component QC samples and the monthly summary.

Every sample is one audited transaction. A failed sample is
recorded with the same care as a pass -- it is the evidence the
process drifted -- while recording errors (a partial panel, an
implausible value, a unit that is not physically here to sample)
refuse the write entirely. The component type is read from the
unit itself, never restated by the operator, so a sample cannot
be filed against the wrong specification table.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from veinline import component_qc as qc
from veinline.blood import ComponentType
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import require_aware
from veinline.validation import require_identifier

# Statuses whose material is not in the building to sample: issued
# units are with a hospital, pooled and split units were consumed
# into child units. Quarantined, available, reserved, returned,
# discarded, and expired units can all be sampled -- end-of-shelf-
# life and discarded-unit QC are exactly where pH and haemolysis
# evidence comes from.
_UNSAMPLEABLE = frozenset({ComponentStatus.ISSUED, ComponentStatus.POOLED,
                           ComponentStatus.SPLIT})


class ComponentQcStore(Repository):
    """QC samples against finished units, and the monthly standing."""

    def record_sample(self, sample_id: str, unit_id: str, sampled_at: datetime, *,
                      measurements: tuple[tuple[qc.QcParameter, Fraction], ...],
                      actor: str, notes: str = "") -> qc.ComponentQcSample:
        """Record one sampled unit and its panel verdict, pass or fail.

        A unit is sampled once: the measurement is destructive or
        consumes the segment, so a second sample of the same unit
        would double-count one bag in the month's pass rate and is
        refused. Sampling before the unit existed is refused;
        sampling after expiry is not, because end-of-life QC is
        performed on units at or past their shelf life by design.
        """
        require_aware(sampled_at, message="sampled_at must carry a timezone")
        checked_id = require_identifier(sample_id, "sample_id")
        with self._write(actor, at=sampled_at) as recorder:
            unit = ComponentStore(self._store).get_unit(unit_id)
            if unit.status in _UNSAMPLEABLE:
                block(f"unit {unit_id} is {unit.status.value}, not here to sample",
                      "unit_not_sampleable")
            if sampled_at < unit.created_at:
                block(f"unit {unit_id} did not exist at {sampled_at.isoformat()}",
                      "sampled_before_creation")
            self._require_new("component_qc_samples", checked_id, "duplicate_sample")
            if self._exists("SELECT 1 FROM component_qc_samples WHERE unit_id = ?",
                            (unit.unit_id,)):
                block(f"unit {unit_id} has already been QC sampled",
                      "unit_already_sampled")
            verdict = qc.assess_sample(unit.component_type, measurements)
            record = qc.ComponentQcSample(
                sample_id=checked_id, unit_id=unit.unit_id,
                component_type=unit.component_type, sampled_at=sampled_at,
                outcome=verdict.outcome, actor=recorder, notes=notes.strip(),
                reason_codes=verdict.reason_codes)
            self._insert("component_qc_samples", record)
            for result in verdict.results:
                self._insert("component_qc_measurements", qc.ComponentQcMeasurement(
                    checked_id, result.parameter, result.value, result.passed,
                    result.lower_limit, result.upper_limit, result.criterion))
            failed = [result.parameter.value for result in verdict.results
                      if not result.passed]
            detail = (f"{unit.component_type.value} unit {unit.unit_id}"
                      f" {verdict.outcome.value}"
                      f" {len(verdict.results) - len(failed)}/{len(verdict.results)}"
                      " parameters in specification")
            if failed:
                detail += f"; out of specification: {', '.join(failed)}"
            action = ("component_qc.sampled" if verdict.passed
                      else "component_qc.sample_failed")
            self._audit_event(recorder, action, checked_id, detail)
        return self.get_sample(checked_id)

    def get_sample(self, sample_id: str) -> qc.ComponentQcSample:
        return self._get("component_qc_samples", sample_id,
                         "qc_sample_not_found", qc.ComponentQcSample)

    def measurements_for(self, sample_id: str) -> tuple[qc.ComponentQcMeasurement, ...]:
        """A sample's measurements in panel order, limits included."""
        self.get_sample(sample_id)
        return self._query_records(
            qc.ComponentQcMeasurement,
            "SELECT * FROM component_qc_measurements WHERE sample_id = ?"
            " ORDER BY rowid", (sample_id,))

    def list_samples(self, *, component_type: ComponentType | None = None,
                     unit_id: str | None = None, limit: int = 100,
                     offset: int = 0) -> tuple[qc.ComponentQcSample, ...]:
        return self._page("component_qc_samples",
                          {"component_type": component_type, "unit_id": unit_id},
                          "sampled_at, sample_id", qc.ComponentQcSample,
                          limit=limit, offset=offset)
