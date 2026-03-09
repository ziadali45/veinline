"""Body-art and reproductive screening for advanced eligibility.

Tattoo/piercing setting and pregnancy, delivery, pregnancy loss, and
breastfeeding intervals, each with its exact deferral window. Split
out of ``eligibility_adv``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.eligibility_common import (
    AdvFinding,
    collect_finding,
    dated_finding,
    open_ended_finding,
    require_not_future,
)
from veinline.failures import reject
from veinline.validation import ParseableEnum, require_int_range


class BodyArtKind(ParseableEnum):
    TATTOO = "tattoo"
    PIERCING = "piercing"
    PERMANENT_MAKEUP = "permanent_makeup"


BODY_ART_DEFERRAL_DAYS = 120


@dataclass(frozen=True)
class BodyArtInput:
    """One tattoo/piercing: when, and whether the setting was sterile.

    A licensed setting using single-use sterile equipment carries no
    deferral in this policy; an unlicensed or unknown setting defers
    for the full window, and a mucosal piercing defers regardless of
    setting because the site cannot be kept sterile while it heals.
    """

    kind: BodyArtKind
    on: date
    licensed_sterile: bool
    mucosal: bool = False


def body_art_deferral_days(entry: BodyArtInput) -> int:
    if entry.mucosal and entry.kind is not BodyArtKind.PIERCING:
        reject("only a piercing can be mucosal", "mucosal_only_piercing")
    if entry.mucosal or not entry.licensed_sterile:
        return BODY_ART_DEFERRAL_DAYS
    return 0


def body_art_findings(entries: tuple[BodyArtInput, ...], *,
                      on: date) -> tuple[AdvFinding, ...]:
    """Latest barring finding per body-art code."""
    latest: dict[str, AdvFinding] = {}
    for entry in entries:
        require_not_future(entry.on, on, "body_art_on")
        days = body_art_deferral_days(entry)
        if days == 0:
            continue
        suffix = "_mucosal" if entry.mucosal else ""
        setting = "mucosal" if entry.mucosal else "unlicensed or unknown setting"
        finding = dated_finding(f"{entry.kind.value}{suffix}_recent", "body_art", entry.on,
                         days, on, detail=f"{entry.kind.value} on {entry.on} "
                         f"({setting}); {days}-day deferral")
        if finding is None:
            continue
        current = latest.get(finding.code)
        if current is None or (finding.eligible_on or date.min) > (
                current.eligible_on or date.min):
            latest[finding.code] = finding
    return tuple(latest[code] for code in sorted(latest))


DELIVERY_DEFERRAL_DAYS = 182
WEANING_DEFERRAL_DAYS = 28
# Pregnancy ending without delivery, by gestation at the end:
# under 12 weeks, 12 to 23 weeks, 24 weeks or more (stillbirth).
_EARLY_END_WEEKS, _LATE_END_WEEKS = 12, 24
_PREGNANCY_END_DAYS = (28, 90, 182)


@dataclass(frozen=True)
class ReproductiveInput:
    """Pregnancy, delivery, pregnancy loss, and breastfeeding facts.

    At most one of ``pregnant``, ``delivered_on``, and
    ``pregnancy_ended_on`` describes the latest pregnancy;
    breastfeeding is tracked beside it because the weaning interval
    and the delivery interval run concurrently and the later of the
    two governs, which the overall decision takes as a maximum.
    """

    pregnant: bool = False
    delivered_on: date | None = None
    delivery_mode: str = ""
    pregnancy_ended_on: date | None = None
    gestation_weeks: int | None = None
    breastfeeding: bool = False
    weaned_on: date | None = None


def _validate_reproductive(entry: ReproductiveInput, on: date) -> None:
    states = sum((entry.pregnant, entry.delivered_on is not None,
                  entry.pregnancy_ended_on is not None))
    if states > 1:
        reject("pregnant, delivered, and pregnancy-ended cannot combine",
               "conflicting_pregnancy_answer")
    if entry.breastfeeding and entry.weaned_on is not None:
        reject("currently breastfeeding and a weaning date cannot both hold",
               "conflicting_breastfeeding_answer")
    if entry.delivered_on is not None and entry.delivery_mode not in (
            "vaginal", "caesarean"):
        reject("delivery needs mode vaginal or caesarean", "unknown_delivery_mode")
    if entry.delivered_on is None and entry.delivery_mode:
        reject("delivery mode given without a delivery date",
               "incomplete_delivery_answer")
    if (entry.pregnancy_ended_on is None) != (entry.gestation_weeks is None):
        reject("pregnancy end needs both its date and gestation weeks",
               "incomplete_pregnancy_end_answer")
    if entry.gestation_weeks is not None:
        require_int_range(entry.gestation_weeks, "gestation_weeks", minimum=4,
                          maximum=42, code="implausible_gestation_weeks")
    if (entry.delivered_on is not None and entry.weaned_on is not None
            and entry.weaned_on < entry.delivered_on):
        reject("weaning date is before the delivery it followed",
               "weaned_before_delivery")
    for field, anchor in (("delivered_on", entry.delivered_on),
                          ("pregnancy_ended_on", entry.pregnancy_ended_on),
                          ("weaned_on", entry.weaned_on)):
        require_not_future(anchor, on, field)


def reproductive_findings(entry: ReproductiveInput, *,
                          on: date) -> tuple[AdvFinding, ...]:
    """Pregnancy/breastfeeding deferrals with exact intervals."""
    _validate_reproductive(entry, on)
    findings: list[AdvFinding] = []
    if entry.pregnant:
        findings.append(open_ended_finding("pregnancy_current", "reproductive",
                                    "currently pregnant; re-screen after delivery"))
    if entry.delivered_on is not None:
        finding = dated_finding("recent_delivery", "reproductive", entry.delivered_on,
                         DELIVERY_DEFERRAL_DAYS, on,
                         detail=f"{entry.delivery_mode} delivery on "
                         f"{entry.delivered_on}; {DELIVERY_DEFERRAL_DAYS}-day deferral")
        collect_finding(findings, finding)
    if entry.pregnancy_ended_on is not None and entry.gestation_weeks is not None:
        band = (0 if entry.gestation_weeks < _EARLY_END_WEEKS
                else 1 if entry.gestation_weeks < _LATE_END_WEEKS else 2)
        days = _PREGNANCY_END_DAYS[band]
        finding = dated_finding("pregnancy_ended_recent", "reproductive",
                         entry.pregnancy_ended_on, days, on,
                         detail=f"pregnancy ended at {entry.gestation_weeks} weeks "
                         f"on {entry.pregnancy_ended_on}; {days}-day deferral")
        collect_finding(findings, finding)
    if entry.breastfeeding:
        findings.append(open_ended_finding("breastfeeding_current", "reproductive",
                                    "currently breastfeeding; re-screen after weaning"))
    if entry.weaned_on is not None:
        finding = dated_finding("breastfeeding_recently_ended", "reproductive",
                         entry.weaned_on, WEANING_DEFERRAL_DAYS, on,
                         detail=f"breastfeeding ended {entry.weaned_on}; "
                         f"{WEANING_DEFERRAL_DAYS}-day deferral")
        collect_finding(findings, finding)
    return tuple(findings)
