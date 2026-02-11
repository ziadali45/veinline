"""Persistence for the typed donor panel.

Membership is the only stored fact: who joined, when, and how
extensively they were typed at joining. Coverage, retention, and
readiness are derived live from the current phenotype snapshot,
the donor's deferral state, and real donation history, so a
corrected phenotype or a fresh deferral moves the reports the
moment it lands instead of leaving a stale panel verdict behind.
Enrolment is audited in the same transaction as the membership.
"""

from __future__ import annotations

from datetime import date, timedelta

from veinline import donor_panel as panel
from veinline.blood import BloodGroup
from veinline.failures import block, missing
from veinline.phenotype_store import PhenotypeStore
from veinline.phenotypes import ANTIGEN_ORDER
from veinline.repository import Repository


class DonorPanelStore(Repository):
    """Panel membership plus live coverage and summary reports."""

    def enrol(self, donor_id: str, enrolled_on: date, *, actor: str,
              notes: str = "") -> panel.PanelMembership:
        """Enrol one extensively typed, recruitable donor.

        A donor with no phenotype, too shallow a typing, or a
        permanent deferral is refused with the reason named;
        re-enrolling a member conflicts rather than rewriting the
        original enrolment evidence.
        """
        with self._write(actor) as recorder:
            donor = self._store.get_donor(donor_id)
            phenotype = PhenotypeStore(self._store).get_phenotype(donor_id)
            panel.require_panel_qualification(
                phenotype, permanently_deferred=donor.permanently_deferred)
            if self._membership_row(donor_id) is not None:
                block(f"donor {donor_id} is already on the typed panel",
                      "duplicate_panel_member")
            record = panel.membership_from_phenotype(
                phenotype, enrolled_on, actor=recorder, notes=notes)
            self._insert("donor_panel_members", record)
            detail = (f"enrolled {enrolled_on.isoformat()}; typed "
                      f"{record.typed_count_at_enrolment}/16 antigens, "
                      f"{record.negative_count_at_enrolment} negative; "
                      f"group {donor.blood_group.value}")
            self._audit_event(recorder, "donor_panel.enrolled", donor_id, detail)
        return self.get_membership(donor_id)

    def _membership_row(self, donor_id: str) -> object:
        return self._query_one(
            "SELECT donor_id FROM donor_panel_members WHERE donor_id = ?",
            (donor_id,))

    def get_membership(self, donor_id: str) -> panel.PanelMembership:
        self._store.get_donor(donor_id)
        if self._membership_row(donor_id) is None:
            missing(f"donor {donor_id} is not on the typed panel",
                    "panel_member_not_found")
        return self._get("donor_panel_members", donor_id,
                         "panel_member_not_found", panel.PanelMembership)

    def list_members(self, *, limit: int = 100,
                     offset: int = 0) -> tuple[panel.PanelMembership, ...]:
        return self._page("donor_panel_members", {}, "enrolled_on, donor_id",
                          panel.PanelMembership, limit=limit, offset=offset)

    def members_as_of(self, as_of: date,
                      window_days: int) -> tuple[panel.PanelMember, ...]:
        """Roster snapshot on ``as_of`` with windowed donation counts.

        Members enrolled after the day, donations collected after
        it, and phenotype results are read as they stand: typing
        has no history table, so a past as-of still judges today's
        snapshot, which the guide states plainly.
        """
        rows = self._query(
            "SELECT m.donor_id, m.enrolled_on, d.blood_group,"
            " d.permanently_deferred, d.deferred_until,"
            " COALESCE(p.bombay, 0) AS bombay"
            " FROM donor_panel_members m JOIN donors d"
            " ON d.donor_id = m.donor_id"
            " LEFT JOIN donor_phenotypes p ON p.donor_id = m.donor_id"
            " WHERE m.enrolled_on <= ? ORDER BY m.donor_id",
            (as_of.isoformat(),))
        results = self._phenotype_results()
        donations = self._donation_counts(as_of, window_days)
        members = []
        for row in rows:
            donor_id = str(row["donor_id"])
            verdicts = results.get(donor_id, {})
            recent, total, last_on = donations.get(donor_id, (0, 0, None))
            members.append(panel.PanelMember(
                donor_id=donor_id,
                blood_group=BloodGroup.parse(str(row["blood_group"])),
                negative_antigens=tuple(name for name in ANTIGEN_ORDER
                                        if verdicts.get(name)),
                positive_antigens=tuple(name for name in ANTIGEN_ORDER
                                        if name in verdicts and not verdicts[name]),
                enrolled_on=date.fromisoformat(str(row["enrolled_on"])),
                permanently_deferred=bool(row["permanently_deferred"]),
                deferred_until=(date.fromisoformat(str(row["deferred_until"]))
                                if row["deferred_until"] else None),
                last_donation_on=last_on, recent_donations=recent,
                total_donations=total, bombay=bool(row["bombay"])))
        return tuple(members)

    def _phenotype_results(self) -> dict[str, dict[str, bool]]:
        rows = self._query(
            "SELECT r.donor_id, r.antigen, r.negative"
            " FROM donor_phenotype_results r"
            " JOIN donor_panel_members m ON m.donor_id = r.donor_id")
        results: dict[str, dict[str, bool]] = {}
        for row in rows:
            results.setdefault(str(row["donor_id"]), {})[str(row["antigen"])] = \
                bool(row["negative"])
        return results

    def _donation_counts(self, as_of: date, window_days: int,
                         ) -> dict[str, tuple[int, int, date | None]]:
        horizon = (as_of - timedelta(days=window_days)).isoformat()
        rows = self._query(
            "SELECT d.donor_id, COUNT(*) AS total,"
            " SUM(CASE WHEN substr(d.collected_at, 1, 10) > ? THEN 1 ELSE 0 END)"
            " AS recent, MAX(substr(d.collected_at, 1, 10)) AS last_on"
            " FROM donations d JOIN donor_panel_members m"
            " ON m.donor_id = d.donor_id"
            " WHERE substr(d.collected_at, 1, 10) <= ? GROUP BY d.donor_id",
            (horizon, as_of.isoformat()))
        return {str(row["donor_id"]): (int(row["recent"]), int(row["total"]),
                                        date.fromisoformat(str(row["last_on"])))
                for row in rows}

    def coverage(self, as_of: date,
                 targets: panel.PanelTargets) -> panel.PanelCoverage:
        members = self.members_as_of(as_of, targets.activity_window_days)
        return panel.panel_coverage(members, as_of, targets)

    def summary(self, as_of: date,
                targets: panel.PanelTargets) -> panel.PanelSummary:
        members = self.members_as_of(as_of, targets.activity_window_days)
        return panel.panel_summary(members, as_of, targets)
