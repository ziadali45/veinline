"""Persistence for massive transfusion protocol activations and packs.

Every write runs its rule checks inside the same transaction as the
insert or update and its audit row, under a non-blank actor who
becomes the activated-by / issued-by / deactivated-by attribution.
Activation requires criteria met or a recorded override; deactivation
requires the recovery criteria or a recorded override, so the record
always says which of the two justified the decision.
"""

from __future__ import annotations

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
