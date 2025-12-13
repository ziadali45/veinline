"""Persistence for patient blood management.

Every write runs its rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
recorded-by/planned-by attribution. Bundle compliance is derived
from the stored screening, plan, salvage, and episodes on read, so
a policy change re-reads history consistently instead of stranding
a stored score.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from veinline import pbm
from veinline.failures import missing
from veinline.pbm_bundle import BundleCompliance, evaluate_bundle
from veinline.records import RecordT
from veinline.repository import Repository
from veinline.timeutil import utc_now


class PbmStore(Repository):
    """PBM screenings, plans, salvage, and episodes over a shared store."""

    def _insert_audited(self, table: str, record: object, record_id: str, code: str, *,
                        action: str, detail: str, actor: str) -> None:
        self._require_new(table, record_id, code)
        self._insert(table, record)
        self._audit_event(actor, action, record_id, detail)

    def get_screening(self, screening_id: str) -> pbm.PreopScreening:
        return self._get("pbm_screenings", screening_id.strip(), "pbm_screening_not_found",
                         pbm.PreopScreening)

    def record_screening(self, screening: pbm.PreopScreening, *, actor: str,
                         today: date | None = None) -> pbm.PreopScreening:
        with self._write(actor) as recorder:
            stored = pbm.validate_screening(replace(screening, recorded_by=recorder),
                                            today=today or utc_now().date())
            self._insert_audited(
                "pbm_screenings", stored, stored.screening_id, "duplicate_pbm_screening",
                action="pbm_screening.record", detail=(
                    f"{stored.patient_ref} {stored.procedure.value} Hb {stored.haemoglobin_g_dl} "
                    f"g/dL ({stored.severity.value}, target {stored.target_hb_g_dl}) screened "
                    f"{stored.screened_on.isoformat()}"), actor=recorder)
        return stored

    def record_plan(self, plan: pbm.PbmPlan, *, actor: str,
                    today: date | None = None) -> pbm.PbmPlan:
        """Record the bundle plan for an existing screening."""
        with self._write(actor) as planner:
            screening = self.get_screening(plan.screening_id.strip())
            stored = pbm.validate_plan(replace(plan, planned_by=planner), screening,
                                       today=today or utc_now().date())
            self._insert_audited(
                "pbm_plans", stored, stored.plan_id, "duplicate_pbm_plan",
                action="pbm_plan.record", detail=(
                    f"{stored.screening_id} iron {stored.iron_action.value} "
                    f"{stored.iron_dose_mg}mg, TXA {stored.txa_decision.value} "
                    f"{stored.txa_dose_mg}mg, salvage {stored.salvage_planned}"),
                actor=planner)
        return stored

    def record_salvage(self, record: pbm.CellSalvageRecord, *, actor: str,
                       today: date | None = None) -> pbm.CellSalvageRecord:
        with self._write(actor) as recorder:
            screening = self.get_screening(record.screening_id.strip())
            stored = pbm.validate_salvage(replace(record, recorded_by=recorder), screening,
                                          today=today or utc_now().date())
            self._insert_audited(
                "pbm_cell_salvage", stored, stored.salvage_id, "duplicate_pbm_salvage",
                action="pbm_salvage.record", detail=(
                    f"{stored.screening_id} collected {stored.collected_ml}ml, processed "
                    f"{stored.processed_ml}ml, returned {stored.returned_ml}ml"), actor=recorder)
        return stored

    def record_episode(self, episode: pbm.TransfusionEpisode, *, actor: str,
                       today: date | None = None) -> pbm.TransfusionEpisode:
        with self._write(actor) as recorder:
            screening = self.get_screening(episode.screening_id.strip())
            stored = pbm.validate_episode(replace(episode, recorded_by=recorder), screening,
                                          today=today or utc_now().date())
            evaluation = pbm.evaluate_episode(stored, screening.procedure)
            self._insert_audited(
                "pbm_transfusion_episodes", stored, stored.episode_id, "duplicate_pbm_episode",
                action="pbm_episode.record", detail=(
                    f"{stored.screening_id} {stored.units_given} unit(s) at Hb "
                    f"{stored.pre_transfusion_hb_g_dl} g/dL, threshold "
                    f"{evaluation.threshold_g_dl}, compliant {evaluation.compliant}"),
                actor=recorder)
        return stored

    def _records_for(self, table: str, screening_id: str, order: str,
                     record_type: type[RecordT]) -> tuple[RecordT, ...]:
        """Every record of one kind for a screening, in record order."""
        self.get_screening(screening_id)
        return self._page(table, {"screening_id": screening_id.strip()}, order, record_type,
                          limit=1000, offset=0)

    def plans_for(self, screening_id: str) -> tuple[pbm.PbmPlan, ...]:
        return self._records_for("pbm_plans", screening_id, "planned_on, plan_id", pbm.PbmPlan)

    def salvage_for(self, screening_id: str) -> tuple[pbm.CellSalvageRecord, ...]:
        return self._records_for("pbm_cell_salvage", screening_id,
                                 "recorded_on, salvage_id", pbm.CellSalvageRecord)

    def episodes_for(self, screening_id: str) -> tuple[pbm.TransfusionEpisode, ...]:
        return self._records_for("pbm_transfusion_episodes", screening_id,
                                 "transfused_on, episode_id", pbm.TransfusionEpisode)

    def compliance(self, screening_id: str) -> BundleCompliance:
        """Bundle score for one screening from its stored records."""
        screening = self.get_screening(screening_id)
        plans = self.plans_for(screening.screening_id)
        return evaluate_bundle(screening, plans[-1] if plans else None,
                                   self.salvage_for(screening.screening_id),
                                   self.episodes_for(screening.screening_id))

    def summary(self, patient_ref: str) -> PatientPbmSummary:
        """Latest screening picture for one patient, bundle included."""
        ref = patient_ref.strip()
        screenings = self._page("pbm_screenings", {"patient_ref": ref},
                                "screened_on, screening_id", pbm.PreopScreening,
                                limit=1000, offset=0)
        if not screenings:
            missing(f"patient {ref} has no PBM screening", "pbm_patient_not_found")
        latest = screenings[-1]
        plans = self.plans_for(latest.screening_id)
        salvage = self.salvage_for(latest.screening_id)
        episodes = self.episodes_for(latest.screening_id)
        bundle = evaluate_bundle(latest, plans[-1] if plans else None, salvage, episodes)
        return PatientPbmSummary(ref, screenings, latest, plans[-1] if plans else None,
                                 salvage, episodes, bundle)

    def non_compliant(self, *, limit: int = 100, offset: int = 0
                      ) -> tuple[PatientPbmSummary, ...]:
        """Patients whose latest bundle is incomplete, worst score first."""
        refs = [str(row[0]) for row in self._query(
            "SELECT DISTINCT patient_ref FROM pbm_screenings ORDER BY patient_ref")]
        flagged = [summary for summary in (self.summary(ref) for ref in refs)
                   if not summary.bundle.compliant]
        flagged.sort(key=lambda summary: (summary.bundle.score, summary.patient_ref))
        return self._page_of(flagged, limit, offset)


@dataclass(frozen=True)
class PatientPbmSummary:
    """One patient's PBM picture, derived from stored records on read."""

    patient_ref: str
    screenings: tuple[pbm.PreopScreening, ...]
    latest: pbm.PreopScreening
    plan: pbm.PbmPlan | None
    salvage: tuple[pbm.CellSalvageRecord, ...]
    episodes: tuple[pbm.TransfusionEpisode, ...]
    bundle: BundleCompliance

    @property
    def anaemic(self) -> bool:
        return self.latest.anaemic

    @property
    def compliant(self) -> bool:
        return self.bundle.compliant
