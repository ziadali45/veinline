"""Persistence for donor ferritin results and supplementation advice.

Every write runs its rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
recorded-by/advised-by attribution. Summaries derive status, trend,
interval, and risk from the stored results on read, so a threshold
change re-reads history consistently instead of stranding a stored
classification.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from veinline import ferritin as fe
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import utc_now


class FerritinStore(Repository):
    """Ferritin results and iron advice over a shared store."""

    def get_result(self, result_id: str) -> fe.FerritinResult:
        return self._get("ferritin_results", result_id.strip(), "ferritin_result_not_found",
                         fe.FerritinResult)

    def record_result(self, result: fe.FerritinResult, *, actor: str,
                      today: date | None = None) -> fe.FerritinResult:
        """Record one assayed result for a registered donor."""
        with self._write(actor) as recorder:
            donor = self._store.get_donor(result.donor_id.strip())
            stored = fe.validate_result(replace(result, recorded_by=recorder),
                                        today=today or utc_now().date())
            self._require_new("ferritin_results", stored.result_id, "duplicate_ferritin_result")
            self._insert("ferritin_results", stored)
            self._audit_event(recorder, "ferritin_result.record", stored.result_id,
                              f"{stored.donor_id} ferritin {stored.ferritin_ng_ml} ng/mL "
                              f"({stored.status(donor.sex).value}) assayed "
                              f"{stored.assayed_on.isoformat()} by {stored.assay}")
        return stored

    def history(self, donor_id: str, *, limit: int = 100,
                offset: int = 0) -> tuple[fe.FerritinResult, ...]:
        """One donor's results in assay order, oldest first."""
        self._store.get_donor(donor_id.strip())
        return self._page("ferritin_results", {"donor_id": donor_id.strip()},
                          "assayed_on, result_id", fe.FerritinResult,
                          limit=limit, offset=offset)

    def latest_result(self, donor_id: str) -> fe.FerritinResult | None:
        self._store.get_donor(donor_id.strip())
        found = self._page("ferritin_results", {"donor_id": donor_id.strip()},
                           "assayed_on DESC, result_id DESC", fe.FerritinResult,
                           limit=1, offset=0)
        return found[0] if found else None

    def record_advice(self, advice: fe.IronSupplementAdvice, *, actor: str,
                      today: date | None = None) -> fe.IronSupplementAdvice:
        """Record supplementation advice, tied to its result if named."""
        with self._write(actor) as adviser:
            self._store.get_donor(advice.donor_id.strip())
            stored = fe.validate_advice(replace(advice, advised_by=adviser),
                                        today=today or utc_now().date())
            if stored.based_on_result_id is not None:
                based_on = self.get_result(stored.based_on_result_id)
                if based_on.donor_id != stored.donor_id:
                    block(f"result {based_on.result_id} belongs to {based_on.donor_id}, "
                          f"not {stored.donor_id}", "advice_result_donor_mismatch")
            self._require_new("iron_supplement_advice", stored.advice_id,
                              "duplicate_iron_advice")
            self._insert("iron_supplement_advice", stored)
            self._audit_event(adviser, "iron_supplement_advice.record", stored.advice_id,
                              f"{stored.donor_id} {stored.preparation.value} "
                              f"{stored.elemental_iron_mg}mg x{stored.doses_per_week}/week "
                              f"for {stored.duration_days}d from "
                              f"{stored.advised_on.isoformat()}")
        return stored

    def list_advice(self, donor_id: str, *, limit: int = 100,
                    offset: int = 0) -> tuple[fe.IronSupplementAdvice, ...]:
        self._store.get_donor(donor_id.strip())
        return self._page("iron_supplement_advice", {"donor_id": donor_id.strip()},
                          "advised_on, advice_id", fe.IronSupplementAdvice,
                          limit=limit, offset=offset)
