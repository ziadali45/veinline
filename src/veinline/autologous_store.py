"""Persistence for autologous predeposit programmes and units.

Every mutation re-derives its rules from the stored rows inside the
same transaction as the write and its audit row: banking checks the
programme's existing units, transitions check the unit's stored
status, and reserve standing is judged live against the operating
day asked about, so a postponed surgery changes the answer without
rewriting history.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from fractions import Fraction

from veinline import autologous as au
from veinline.repository import Repository
from veinline.validation import validate_page


class AutologousStore(Repository):
    """Predeposit programmes and banked units over a shared store."""

    def enrol(self, programme: au.AutologousProgramme, *, at: datetime,
              actor: str) -> au.ScheduleAssessment:
        """Enrol one programme, audited with its schedule verdict."""
        with self._write(actor, at) as recorder:
            checked = au.validate_programme(replace(programme, actor=recorder))
            self._require_new("autologous_programmes", checked.programme_id,
                              "duplicate_autologous_programme")
            plan = au.plan_schedule(checked)
            self._insert("autologous_programmes", checked)
            self._audit_event(
                recorder, "autologous.enrol", checked.programme_id,
                f"{checked.patient_ref} surgery {checked.surgery_on.isoformat()} "
                f"units {checked.units_requested} feasible {plan.feasible} "
                f"reasons {','.join(plan.reason_codes) or '-'}")
        return plan

    def get_programme(self, programme_id: str) -> au.AutologousProgramme:
        return self._get("autologous_programmes", programme_id.strip(),
                         "autologous_programme_not_found", au.AutologousProgramme)

    def list_programmes(self, *, status: au.ProgrammeStatus | None = None,
                        limit: int = 100,
                        offset: int = 0) -> tuple[au.AutologousProgramme, ...]:
        validate_page(limit, offset)
        return self._page("autologous_programmes", {"status": status},
                          "surgery_on, programme_id", au.AutologousProgramme,
                          limit=limit, offset=offset)

    def units(self, programme_id: str) -> tuple[au.AutologousUnit, ...]:
        self.get_programme(programme_id)
        return self._query_records(
            au.AutologousUnit,
            "SELECT * FROM autologous_units WHERE programme_id = ?"
            " ORDER BY donated_on, unit_id", (programme_id.strip(),))

    def bank(self, unit_id: str, programme_id: str, *, donated_on: date,
             haemoglobin_g_l: Fraction, at: datetime,
             actor: str) -> au.AutologousUnit:
        """Bank one predeposit donation under every programme gate."""
        with self._write(actor, at) as recorder:
            programme = self.get_programme(programme_id)
            self._require_new("autologous_units", unit_id.strip(),
                              "duplicate_autologous_unit")
            unit = au.bank_unit(unit_id, programme, donated_on=donated_on,
                                haemoglobin_g_l=haemoglobin_g_l,
                                existing=self.units(programme_id))
            stored = replace(unit, actor=recorder)
            self._insert("autologous_units", stored)
            self._audit_event(
                recorder, "autologous.bank", stored.unit_id,
                f"{programme.patient_ref} programme {programme.programme_id} "
                f"donated {donated_on.isoformat()} "
                f"expires {stored.expires_on.isoformat()} "
                f"haemoglobin {haemoglobin_g_l} g/L")
        return stored

    def transition(self, unit_id: str, target: au.UnitStatus, *, on: date,
                   at: datetime, actor: str) -> au.AutologousUnit:
        """Move one banked unit to its terminal state, audited."""
        with self._write(actor, at) as recorder:
            unit = self._get("autologous_units", unit_id.strip(),
                             "autologous_unit_not_found", au.AutologousUnit)
            moved = au.transition(unit, target, on=on)
            self._update("autologous_units", unit.unit_id,
                         {"status": target.value, "actor": recorder})
            self._audit_event(
                recorder, f"autologous.{target.value}", unit.unit_id,
                f"programme {unit.programme_id} {unit.status.value} -> "
                f"{target.value} on {on.isoformat()}")
        return replace(moved, actor=recorder)

    def reserve(self, programme_id: str, *,
                surgery_on: date) -> au.ReserveAssessment:
        """Reserve standing against an operating day, judged live."""
        programme = self.get_programme(programme_id)
        return au.assess_reserve(programme, self.units(programme_id),
                                 surgery_on=surgery_on)
