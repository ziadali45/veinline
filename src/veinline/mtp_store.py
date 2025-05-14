"""Persistence for massive transfusion protocol activations and packs.

Every write runs its rule checks inside the same transaction as the
insert or update and its audit row, under a non-blank actor who
becomes the activated-by / issued-by / deactivated-by attribution.
Activation requires criteria met or a recorded override; deactivation
requires the recovery criteria or a recorded override, so the record
always says which of the two justified the decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline import mtp
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import format_datetime, utc_now


class MtpStore(Repository):
    """MTP activations and pack issues over a shared store."""

    def get_activation(self, activation_id: str) -> mtp.Activation:
        return self._get("mtp_activations", activation_id.strip(),
                         "mtp_activation_not_found", mtp.Activation)

    def list_activations(self, *, patient_ref: str | None = None,
                         status: mtp.ActivationStatus | None = None,
                         limit: int = 100, offset: int = 0) -> tuple[mtp.Activation, ...]:
        return self._page("mtp_activations",
                          {"patient_ref": patient_ref, "status": status},
                          "activated_at, activation_id", mtp.Activation,
                          limit=limit, offset=offset)

    def activate(self, assessment: mtp.ActivationAssessment, *, activation_id: str,
                 actor: str, at: datetime | None = None, override_reason: str = "",
                 notes: str = "") -> mtp.Activation:
        """Activate for a patient meeting criteria, or on stated override."""
        verdict = mtp.assess_activation(assessment)
        override = override_reason.strip()
        if not verdict.criteria_met and not override:
            block(f"activation criteria not met for {assessment.patient_ref} "
                  f"(ABC {verdict.abc_score}, shock index {verdict.shock_index}); "
                  "an override reason is required", "activation_criteria_not_met")
        with self._write(actor, at=at) as activator:
            checked = mtp.validate_activation(mtp.Activation(
                activation_id=activation_id, patient_ref=assessment.patient_ref,
                mechanism=assessment.mechanism, systolic_bp=assessment.systolic_bp,
                heart_rate=assessment.heart_rate, fast_positive=assessment.fast_positive,
                abc_score=verdict.abc_score, shock_index=verdict.shock_index,
                status=mtp.ActivationStatus.ACTIVE, activated_at=at or utc_now(),
                activated_by=activator, override_reason=override, notes=notes))
            self._require_new("mtp_activations", checked.activation_id,
                              "duplicate_mtp_activation")
            if self._exists("SELECT 1 FROM mtp_activations WHERE patient_ref = ?"
                            " AND status = ?", (checked.patient_ref,
                                                mtp.ActivationStatus.ACTIVE.value)):
                block(f"{checked.patient_ref} already has an active MTP activation",
                      "duplicate_active_activation")
            self._insert("mtp_activations", checked)
            basis = ", ".join(verdict.reasons) or f"override: {override}"
            self._audit_event(activator, "mtp_activation.activate", checked.activation_id,
                              f"{checked.patient_ref} ABC {verdict.abc_score} "
                              f"shock index {verdict.shock_index} ({basis})")
        return self.get_activation(checked.activation_id)

    def deactivate(self, activation_id: str, *, actor: str, bleeding_controlled: bool,
                   systolic_bp: int, heart_rate: int, labs: mtp.LabPanel | None = None,
                   at: datetime | None = None,
                   override_reason: str = "") -> mtp.Activation:
        """Deactivate once recovery criteria are met, or on stated override."""
        verdict = mtp.assess_deactivation(bleeding_controlled=bleeding_controlled,
                                          systolic_bp=systolic_bp, heart_rate=heart_rate,
                                          labs=labs)
        override = override_reason.strip()
        if not verdict.ready and not override:
            block(f"deactivation criteria not met for {activation_id}: "
                  + ", ".join(verdict.unmet), "deactivation_criteria_not_met")
        with self._write(actor, at=at) as deactivator:
            current = self.get_activation(activation_id)
            if current.status is not mtp.ActivationStatus.ACTIVE:
                block(f"activation {current.activation_id} is already deactivated",
                      "mtp_already_deactivated")
            when = at or utc_now()
            if when < current.activated_at:
                block("deactivation is before activation", "deactivation_before_activation")
            reason = override or "recovery criteria met"
            self._update("mtp_activations", current.activation_id, {
                "status": mtp.ActivationStatus.DEACTIVATED.value,
                "deactivated_at": format_datetime(when), "deactivated_by": deactivator,
                "deactivation_reason": reason})
            self._audit_event(deactivator, "mtp_activation.deactivate",
                              current.activation_id,
                              f"{current.patient_ref} shock index {verdict.shock_index} "
                              f"({reason})")
        return self.get_activation(activation_id)


    def get_pack(self, pack_id: str) -> mtp.PackIssue:
        return self._get("mtp_pack_issues", pack_id.strip(),
                         "mtp_pack_not_found", mtp.PackIssue)

    def list_packs(self, activation_id: str) -> tuple[mtp.PackIssue, ...]:
        self.get_activation(activation_id)
        return self._page("mtp_pack_issues", {"activation_id": activation_id.strip()},
                          "pack_number", mtp.PackIssue, limit=mtp.MAX_PACKS_PLANNED)

    def issue_pack(self, activation_id: str, *, actor: str, pack_id: str | None = None,
                   at: datetime | None = None, rbc_issued: int = mtp.PACK_RED_CELLS,
                   plasma_issued: int = mtp.PACK_PLASMA,
                   platelet_doses_issued: int = mtp.PACK_PLATELET_DOSES,
                   rbc_transfused: int | None = None, plasma_transfused: int | None = None,
                   platelet_doses_transfused: int | None = None, rbc_returned: int = 0,
                   plasma_returned: int = 0, platelet_doses_returned: int = 0,
                   rbc_wasted: int = 0, plasma_wasted: int = 0,
                   platelet_doses_wasted: int = 0, notes: str = "") -> mtp.PackIssue:
        """Issue the next pack against an active activation.

        Counts default to the standard balanced pack, fully transfused:
        an unstated transfused count is issued minus returned minus
        wasted, so recording only the exceptions still accounts for
        every item. Pack numbers are sequential per activation.
        """
        def transfused(stated: int | None, issued: int, returned: int, wasted: int) -> int:
            return issued - returned - wasted if stated is None else stated

        with self._write(actor, at=at) as issuer:
            activation = self.get_activation(activation_id)
            if activation.status is not mtp.ActivationStatus.ACTIVE:
                block(f"activation {activation.activation_id} is deactivated; "
                      "no further packs may issue", "mtp_not_active")
            number = self._count_where("mtp_pack_issues", "activation_id",
                                       activation.activation_id) + 1
            when = at or utc_now()
            if when < activation.activated_at:
                block("pack issued before activation", "pack_before_activation")
            checked = mtp.validate_pack_issue(mtp.PackIssue(
                pack_id=pack_id or f"{activation.activation_id}-P{number}",
                activation_id=activation.activation_id, pack_number=number,
                issued_at=when, issued_by=issuer, rbc_issued=rbc_issued,
                plasma_issued=plasma_issued, platelet_doses_issued=platelet_doses_issued,
                rbc_transfused=transfused(rbc_transfused, rbc_issued, rbc_returned, rbc_wasted),
                plasma_transfused=transfused(plasma_transfused, plasma_issued,
                                             plasma_returned, plasma_wasted),
                platelet_doses_transfused=transfused(
                    platelet_doses_transfused, platelet_doses_issued,
                    platelet_doses_returned, platelet_doses_wasted),
                rbc_returned=rbc_returned, plasma_returned=plasma_returned,
                platelet_doses_returned=platelet_doses_returned, rbc_wasted=rbc_wasted,
                plasma_wasted=plasma_wasted,
                platelet_doses_wasted=platelet_doses_wasted, notes=notes))
            self._require_new("mtp_pack_issues", checked.pack_id, "duplicate_mtp_pack")
            self._insert("mtp_pack_issues", checked)
            returned = (checked.rbc_returned + checked.plasma_returned
                        + checked.platelet_doses_returned)
            wasted = checked.rbc_wasted + checked.plasma_wasted + checked.platelet_doses_wasted
            self._audit_event(
                issuer, "mtp_pack_issue.issue", checked.pack_id,
                f"{activation.patient_ref} pack {number}: issued "
                f"{checked.rbc_issued}R/{checked.plasma_issued}P/"
                f"{checked.platelet_doses_issued}Plt, transfused "
                f"{checked.rbc_transfused}/{checked.plasma_transfused}/"
                f"{checked.platelet_doses_transfused}, returned "
                f"{returned}, wasted {wasted}")
        return self.get_pack(checked.pack_id)

    def summary(self, activation_id: str) -> MtpSummary:
        """Activation, its packs, exact ratio compliance, and next pack."""
        activation = self.get_activation(activation_id)
        packs = self.list_packs(activation.activation_id)
        next_pack = (mtp.plan_pack(len(packs) + 1)
                     if activation.status is mtp.ActivationStatus.ACTIVE
                     and len(packs) < mtp.MAX_PACKS_PLANNED else None)
        return MtpSummary(activation, packs, mtp.summarise_packs(packs), next_pack)


@dataclass(frozen=True)
class MtpSummary:
    activation: mtp.Activation
    packs: tuple[mtp.PackIssue, ...]
    totals: mtp.PackSummary
    next_pack: mtp.PackPlan | None
