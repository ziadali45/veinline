"""Persistence for HLA-matched platelet support.

Typing is a snapshot replaced whole on re-type, for patient and
donor alike; antibody panels and CCI episodes are append-only
history, because sensitisation and refractoriness are patterns over
time and yesterday's panel is evidence, not clutter. The latest
panel decides today's specificities. Every write carries its actor
into the audit trail in the same transaction, through the shared
``Repository`` contract.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from veinline.hla_platelets import (
    AntibodyPanel,
    CciEpisode,
    CrossmatchResult,
    DonorHlaTyping,
    PatientHlaTyping,
    PlateletSelection,
    RefractorinessAssessment,
    assess_refractoriness,
    check_specificities_not_self,
    select_donors,
    validate_antibody_panel,
    validate_cci_episode,
    validate_donor_typing,
    validate_patient_typing,
)
from veinline.records import from_row, render_values
from veinline.repository import Repository


@dataclass(frozen=True)
class PatientHlaSummary:
    """Everything known about one patient's platelet support."""

    patient_ref: str
    typing: PatientHlaTyping | None
    latest_panel: AntibodyPanel | None
    antibody_panels: int
    assessment: RefractorinessAssessment

    @property
    def specificities(self) -> tuple[str, ...]:
        return self.latest_panel.specificities if self.latest_panel else ()


@dataclass(frozen=True)
class RankedDonors:
    """A patient's summary beside the donor selection for them.

    ``selection`` is None only when the patient has no typing to
    match against; ``reason_codes`` then says so, so the CLI can
    answer with that payload instead of an error.
    """

    summary: PatientHlaSummary
    selection: PlateletSelection | None
    reason_codes: tuple[str, ...]


RecordT = TypeVar("RecordT")
TypingT = TypeVar("TypingT", bound="PatientHlaTyping | DonorHlaTyping")


class HlaPlateletStore(Repository):
    """HLA typing, antibody panels, and CCI episodes in one database."""

    def record_patient_typing(self, record: PatientHlaTyping, *, actor: str
                              ) -> PatientHlaTyping:
        checked = validate_patient_typing(record)

        def guard() -> None:
            panel = self.latest_antibody_panel(checked.patient_ref)
            if panel is not None:
                check_specificities_not_self(checked.typing, panel)

        return self._record_typing("hla_patient_typings", "patient_ref", checked,
                                   checked.patient_ref, actor=actor, guard=guard)

    def record_donor_typing(self, record: DonorHlaTyping, *, actor: str) -> DonorHlaTyping:
        checked = validate_donor_typing(record)
        return self._record_typing(
            "hla_donor_typings", "donor_id", checked, checked.donor_id, actor=actor,
            guard=lambda: self._store.get_donor(checked.donor_id))

    def _record_typing(self, table: str, key_column: str, checked: TypingT, subject: str, *,
                       actor: str, guard: Callable[[], object]) -> TypingT:
        """Upsert one typing snapshot under its guard, audited as one write."""
        with self._write(actor, checked.typed_at) as recorder:
            guard()
            self._upsert(table, key_column, checked, subject)
            self._audit_event(recorder, f"{table[:-1]}.record", subject,
                              checked.typing.describe())
        return checked

    def _upsert(self, table: str, key_column: str, record: object, key: str) -> None:
        """Insert a typing snapshot, or replace the previous one whole.

        Table and column are internal literals from the two callers
        above; the key value is bound, as everywhere in the stores.
        """
        if self._exists(f"SELECT 1 FROM {table} WHERE {key_column} = ?", (key,)):
            values = render_values(record, storage=True)
            self._update(table, key,
                         {column: value for column, value in values.items()
                          if column != key_column})
        else:
            self._insert(table, record)

    def patient_typing(self, patient_ref: str) -> PatientHlaTyping | None:
        return self._typing_row("hla_patient_typings", "patient_ref", patient_ref,
                                PatientHlaTyping)

    def donor_typing(self, donor_id: str) -> DonorHlaTyping | None:
        return self._typing_row("hla_donor_typings", "donor_id", donor_id, DonorHlaTyping)

    def _typing_row(self, table: str, key_column: str, key: str,
                    record_type: type[RecordT]) -> RecordT | None:
        row = self._query_one(f"SELECT * FROM {table} WHERE {key_column} = ?", (key.strip(),))
        return from_row(record_type, row) if row is not None else None

    def list_donor_typings(self) -> tuple[DonorHlaTyping, ...]:
        rows = self._query("SELECT * FROM hla_donor_typings ORDER BY donor_id")
        return tuple(from_row(DonorHlaTyping, row) for row in rows)

    def record_antibody_panel(self, panel: AntibodyPanel, *, actor: str) -> AntibodyPanel:
        checked = validate_antibody_panel(panel)
        with self._write(actor, checked.tested_at) as recorder:
            typing = self.patient_typing(checked.patient_ref)
            if typing is not None:
                check_specificities_not_self(typing.typing, checked)
            self._require_new("hla_antibody_panels", checked.panel_id, "duplicate_antibody_panel")
            self._insert("hla_antibody_panels", checked)
            detail = (f"PRA {checked.pra_percent}% ({checked.panel_reactive}/"
                      f"{checked.panel_total}) {checked.sensitisation.value}"
                      f" specificities {','.join(checked.specificities) or 'none'}")
            self._audit_event(recorder, "hla_antibody_panel.record", checked.panel_id,
                              f"{checked.patient_ref} {detail}")
        return checked

    def antibody_history(self, patient_ref: str) -> tuple[AntibodyPanel, ...]:
        return self._patient_history("hla_antibody_panels", "tested_at, panel_id",
                                     patient_ref, AntibodyPanel)

    def latest_antibody_panel(self, patient_ref: str) -> AntibodyPanel | None:
        history = self.antibody_history(patient_ref)
        return history[-1] if history else None

    def record_cci_episode(self, episode: CciEpisode, *, actor: str) -> CciEpisode:
        checked = validate_cci_episode(episode)
        with self._write(actor, checked.transfused_at) as recorder:
            self._require_new("hla_cci_episodes", checked.episode_id, "duplicate_cci_episode")
            self._insert("hla_cci_episodes", checked)
            verdict = "poor" if checked.poor else "adequate"
            self._audit_event(recorder, "hla_cci_episode.record", checked.episode_id,
                              f"{checked.patient_ref} {checked.timing.value}"
                              f" CCI {checked.cci} {verdict}")
        return checked

    def cci_episodes(self, patient_ref: str) -> tuple[CciEpisode, ...]:
        return self._patient_history("hla_cci_episodes", "transfused_at, episode_id",
                                     patient_ref, CciEpisode)

    def _patient_history(self, table: str, order: str, patient_ref: str,
                         record_type: type[RecordT]) -> tuple[RecordT, ...]:
        rows = self._query(f"SELECT * FROM {table} WHERE patient_ref = ? ORDER BY {order}",
                           (patient_ref.strip(),))
        return tuple(from_row(record_type, row) for row in rows)

    def patient_summary(self, patient_ref: str) -> PatientHlaSummary:
        ref = patient_ref.strip()
        history = self.antibody_history(ref)
        return PatientHlaSummary(
            patient_ref=ref, typing=self.patient_typing(ref),
            latest_panel=history[-1] if history else None,
            antibody_panels=len(history),
            assessment=assess_refractoriness(self.cci_episodes(ref)))

    def ranked_donors(self, patient_ref: str, *,
                      crossmatch: dict[str, CrossmatchResult] | None = None) -> RankedDonors:
        """Ranked selectable donors for a patient, or why there are none."""
        summary = self.patient_summary(patient_ref)
        if summary.typing is None:
            return RankedDonors(summary, None, ("patient_not_typed",))
        pool = tuple((record.donor_id, record.typing) for record in self.list_donor_typings())
        selection = select_donors(summary.typing.typing, pool,
                                  specificities=summary.specificities, crossmatch=crossmatch)
        reasons = () if selection.has_match else ("no_selectable_donor",)
        return RankedDonors(summary, selection, reasons)
