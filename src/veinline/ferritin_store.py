"""Persistence for donor ferritin results and supplementation advice.

Every write runs its rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
recorded-by/advised-by attribution. Summaries derive status, trend,
interval, and risk from the stored results on read, so a threshold
change re-reads history consistently instead of stranding a stored
classification.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline import ferritin as fe
from veinline.donors import Sex
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now
from veinline.validation import validate_page

# Red-cell donations are the ones that spend iron stores; platelet
# and plasma apheresis do not count toward donation frequency here.
_RED_CELL_TYPES = "('whole_blood', 'double_red_cells')"
_SEVERITY = {fe.IronStatus.DEFICIENT: 0, fe.IronStatus.BORDERLINE: 1,
             fe.IronStatus.ADEQUATE: 2, fe.IronStatus.HIGH: 3}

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

    def _all_results(self, donor_id: str) -> tuple[fe.FerritinResult, ...]:
        rows = self._query(
            "SELECT * FROM ferritin_results WHERE donor_id = ?"
            " ORDER BY assayed_on, result_id", (donor_id,))
        return tuple(from_row(fe.FerritinResult, row) for row in rows)

    def _donation_frequency(self, donor_id: str, on: date) -> tuple[int, date | None]:
        """Red-cell donations in the year to ``on``, and the latest date."""
        window_start = (on - timedelta(days=364)).isoformat()
        counted = self._count(
            f"SELECT COUNT(*) FROM donations WHERE donor_id = ?"
            f" AND donation_type IN {_RED_CELL_TYPES}"
            " AND substr(collected_at, 1, 10) BETWEEN ? AND ?",
            (donor_id, window_start, on.isoformat()))
        row = self._query_one(
            f"SELECT MAX(substr(collected_at, 1, 10)) AS latest FROM donations"
            f" WHERE donor_id = ? AND donation_type IN {_RED_CELL_TYPES}"
            " AND substr(collected_at, 1, 10) <= ?", (donor_id, on.isoformat()))
        latest = row["latest"] if row is not None else None
        return counted, date.fromisoformat(str(latest)) if latest else None

    def summary(self, donor_id: str, *, on: date | None = None) -> DonorIronSummary:
        """Status, trend, interval, deferral, plan, and risk for a donor."""
        donor = self._store.get_donor(donor_id.strip())
        as_of = on or utc_now().date()
        results = self._all_results(donor.donor_id)
        donations, last_donation = self._donation_frequency(donor.donor_id, as_of)
        advice = self.list_advice(donor.donor_id, limit=1000)
        if not results:
            return DonorIronSummary(donor.donor_id, donor.sex, None, None, 0, donations,
                                    last_donation, None, None, None, None,
                                    advice[-1] if advice else None, ())
        latest = results[-1]
        trend = fe.trend_analysis(results, donor.sex)
        return DonorIronSummary(
            donor.donor_id, donor.sex, latest, latest.status(donor.sex), len(results),
            donations, last_donation,
            fe.recommend_interval(latest.ferritin_ng_ml, donor.sex,
                                  donations_last_year=donations,
                                  last_donation_on=last_donation),
            trend, fe.deferral_recommendation(latest, donor.sex),
            fe.supplement_plan(latest.status(donor.sex)),
            advice[-1] if advice else None,
            fe.risk_reasons(latest, donor.sex, trend, donations))

    def at_risk(self, *, on: date | None = None, limit: int = 100,
                offset: int = 0) -> tuple[DonorIronSummary, ...]:
        """At-risk donors, most severe first, then lowest ferritin."""
        validate_page(limit, offset)
        donor_ids = [str(row[0]) for row in self._query(
            "SELECT DISTINCT donor_id FROM ferritin_results ORDER BY donor_id")]
        summaries = [self.summary(donor_id, on=on) for donor_id in donor_ids]
        flagged = [summary for summary in summaries if summary.at_risk]
        flagged.sort(key=lambda s: (_SEVERITY[s.status] if s.status else 9,
                                    s.latest.ferritin_ng_ml if s.latest else 0,
                                    s.donor_id))
        return tuple(flagged[offset:offset + limit])


@dataclass(frozen=True)
class DonorIronSummary:
    """One donor's iron picture, derived from stored results on read."""

    donor_id: str
    sex: Sex
    latest: fe.FerritinResult | None
    status: fe.IronStatus | None
    result_count: int
    donations_last_year: int
    last_donation_on: date | None
    interval: fe.IntervalRecommendation | None
    trend: fe.FerritinTrend | None
    deferral: fe.DeferralRecommendation | None
    supplement_plan: fe.SupplementPlan | None
    latest_advice: fe.IronSupplementAdvice | None
    risk_reasons: tuple[str, ...]

    @property
    def at_risk(self) -> bool:
        return bool(self.risk_reasons)


