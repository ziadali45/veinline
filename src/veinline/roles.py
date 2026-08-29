"""Operator registry and role-based permission checks.

The registry maps an audit actor name to a role. It is deliberately
opt-in: while no operator is registered the CLI keeps its original
single-operator behaviour (any non-blank ``--actor`` may mutate, and
the name is attribution only). Registering the first operator turns
enforcement on, so that first operator must be an admin; from then on
every mutating CLI command checks that its actor is a registered,
active operator whose role meets the area's minimum. Reads are never
checked: a viewer, and even an unregistered name, may look.

Roles are ordered viewer < operator < admin. Operational mutations
need operator; the areas that move the whole database or the registry
itself (``backup``, ``data``, ``operator``) need admin, because a
backup or an export carries every donor record with it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from veinline.failures import block, missing
from veinline.records import from_row
from veinline.repository import Repository
from veinline.store import Store
from veinline.validation import ParseableEnum, require_text


class Role(ParseableEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"

    @property
    def rank(self) -> int:
        return _ROLE_RANKS[self]

    def meets(self, minimum: Role) -> bool:
        return self.rank >= minimum.rank


_ROLE_RANKS = {Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


@dataclass(frozen=True)
class Operator:
    actor: str
    role: Role
    active: bool = True


def validate_operator(operator: Operator) -> Operator:
    actor = require_text(operator.actor, "operator", code="blank_operator",
                         message="operator actor name must not be blank")
    return replace(operator, actor=actor)


# Minimum role per command area for a mutation. Areas not listed are
# operational and need operator; listing them all would only repeat
# that default, so only the admin areas are spelled out.
ADMIN_AREAS = frozenset({"backup", "data", "operator"})

# Subcommand verbs that only read. Anything else is treated as a
# mutation, so a new mutating verb is enforced by default and a new
# read verb must be added here deliberately. ``lookback`` is a
# container whose own subcommand (list/resolve) decides.
READ_VERBS = frozenset({
    "list", "show", "check", "label-check", "panel", "summary", "totals", "stock",
    "targets", "excursions", "expiring", "shortages", "fefo", "allocations", "issues",
    "shipments", "shipment-show", "returns", "antibodies", "antigens", "coverage",
    "donors-for", "rare-donors", "match", "history", "follow-ups", "deferrals",
    "assessments", "units", "documents", "overdue", "schedule", "utilisation",
    "machine-list", "location-list", "location-show", "temperature-list", "verify",
    "unit", "donor", "lookback", "collections", "wastage", "cover", "retention",
    "turnaround", "forecast", "price-lists", "contracts", "invoices", "statement",
    "campaigns", "candidates", "invitations", "progress",
    "vehicles", "plans",
    "lots", "low-stock", "runs", "chart-summary",
    "questions", "rules", "evaluate",
    "suggest",
    # Competency reads: ``check`` and ``overdue`` above already cover
    # its other two reports; define/staff-add/train/assess mutate.
    "matrix",
    "patients", "plan", "exposure", "volume", "sets", "aliquots",
    "predict", "discrepancies", "variant-donors",
    # Audit reads; topic-add/cycle-add/case-add/analyse/action-add/close mutate.
    "topics", "cycles", "sample", "compare",
    # Stem cell reads: ``units`` above already covers listing;
    # unit-add/reserve/release/discard mutate.
    "search",
    # Therapeutic reads: ``patients`` and ``volume`` above already
    # cover two; patient-add/course-add/session-record/adverse-record mutate.
    "courses", "sessions",
    # Ferritin reads: ``history`` above already covers one;
    # record/advise mutate, and ``status`` is area-scoped below.
    "at-risk", "trend",
    # PBM reads: ``summary`` above already covers one;
    # screen/plan/salvage/episode mutate (plan is area-scoped below).
    "compliance", "non-compliant",
    # EQA reads; scheme/distribution/sample/result/action verbs mutate.
    "schemes", "distributions", "distribution-show", "samples", "results",
    "performance", "actions",
    # Health reads: ``check`` above already covers one; both only report.
    "metrics",
    # Autologous reads: ``list`` above already covers listing;
    # enrol/bank/transfuse/discard/expire mutate.
    "standing",
    # Counselling reads: ``overdue`` and ``summary`` above already
    # cover both; notify/attempt/session/partner verbs mutate.
    # Custody reads; register/transfer/receive/accept/aliquot/dispose mutate.
    "timeline", "rejected", "retention-due",
    # Pathogen reads: ``summary`` above already covers one; ``treat``
    # mutates and ``check`` records a quality check (area-scoped below).
    # Accreditation reads; standard/clause/evidence/assessment adds,
    # assessment-start/close, assess and action verbs mutate. ``actions``,
    # ``assessments``, ``overdue`` and ``summary`` above cover three more.
    "standards", "clauses", "evidence", "findings", "score", "readiness",
    # HLA reads: ``match`` above already covers the ranked donor list;
    # type/antibody/cci mutate.
    # Wastage reads: ``summary`` above already covers one; record mutates.
    "pareto", "expiry-risk",
    # Reaction workup reads; report mutates, and workup
    # --complete-test checks the operator role in its handler.
    "workup",
    # Inventory-opt reads; par/simulate record audited policies/runs.
    # Forecast-adv predict (above) only replays a stored run;
    # fit/backtest record audited model runs and mutate.
    # Routes summary is the ``summary`` read above; plan/optimise
    # record audited plans (area-scoped mutations below).
    "age",
    # Retention reads: ``at-risk`` above already covers one;
    # reactivate creates a campaign and mutates.
    "cohorts",
    # Exchange reads: ``plans``/``sessions``/``summary`` above cover
    # three; plan/session mutate (area-scoped below).
    "check-unit",
    # Rare-blood reads: ``search`` and ``summary`` above already cover
    # both; register/freeze/thaw/request/request-advance mutate.
    # Donor-safety reads: ``summary`` above already covers the rates
    # return; report/followup mutate, ``events`` only lists.
    "events",
    # Appointment reads: ``list``/``summary`` above already cover two;
    # session/book/cancel/outcome mutate, these only report.
    "waitlist", "reminders",
    # Maintenance reads: ``schedule``/``summary``/``contracts`` above cover
    # two; plan/complete/breakdown-record/breakdown-restore/part-add/
    # part-use/contract-add mutate.
    "breakdown", "calibration", "parts",
    # Audit-dataset reads; submit mutates, list is the read above.
    "validate", "benchmark",
    # Iron-program reads: ``summary`` above already covers the only
    # report; enrol/dispense mutate and are enforced by default.
    # Cold-chain reads: ``summary`` above only reports;
    # qualify/mapping record audited verdicts and mutate.
    # SLA reads; define/measure record audited verdicts and mutate.
    "scorecard",
    # Component-QC reads: ``summary`` above only reports; ``sample``
    # records an audited sample (area-scoped mutation below, because
    # audit ``sample`` above only reads).
    # Eligibility reads: ``summary`` above only reports and
    # ``medications`` lists the catalogue; assess records and mutates.
    "medications",
    # Committee containers: meet/action own subcommands decide;
    # add/close mutate, list/summary (above) only read.
    "meet", "action",
    # Donor-panel reads: ``coverage`` and ``summary`` above only
    # report; enrol records an audited membership and mutates.
    # Fractionation reads: ``summary`` and ``show`` above only report;
    # pool/ship/yield record audited writes and ``lookback`` implicates
    # pools (area-scoped mutation below, because other lookbacks read).
    "pools",
    # Recall-campaign reads: ``summary`` above only reports;
    # launch/record record audited writes and mutate by default.
    # Threshold reads: ``summary`` above only reports and ``assess``
    # only judges (area-scoped below, other assesses mutate);
    # record records an audited decision and mutates by default.
    # Site-eval reads: ``summary`` above only reports and ``rank``
    # only orders latest evaluations; ``evaluate`` records an
    # audited evaluation (area-scoped mutation below, because the
    # screening ``evaluate`` above only reads).
    "rank",
    # Consent reads: ``summary`` above only reports coverage;
    # grant/withdraw record audited consent and mutate by default.
    # Remote-issue reads: ``stock`` and ``summary`` above only
    # report the latest fridge standing; ``issue`` records an
    # audited issue against a frozen stock snapshot and mutates.
    # Antibody reads: ``analyse`` and ``history`` only report;
    # open/cell/conclude/history-record and status moves mutate.
    "analyse",
})

# Read verbs whose spelling is a mutation in another area: ``qc``
# and ``ferritin`` status only report, while ``hospital status`` closes
# the hospital, so the verb alone cannot decide. Area-scoped reads
# are listed here and checked with the area in hand.
READ_VERBS_BY_AREA = {"qc": frozenset({"status"}), "ferritin": frozenset({"status"}),
                      # Post-donation letter only renders; notify records.
                      "post-donation": frozenset({"letter"}),
                      # MTP assess only judges criteria; competency assess mutates.
                      "mtp": frozenset({"assess"}),
                      # Threshold assess only judges a decision;
                      # shortage/competency assess record and mutate.
                      "thresholds": frozenset({"assess"}),
                      # Bacterial assess only judges the culture.
                      "bacterial-screening": frozenset({"assess"})}

# Mutation verbs whose spelling is a read in another area: ``pbm plan``
# records a bundle plan, while ``neonatal plan`` only reports volumes,
# and ``pathogen check`` records a quality check while other areas'
# ``check`` only reports, so the verb alone cannot decide. Checked
# before the read set.
MUTATION_VERBS_BY_AREA = {"pbm": frozenset({"screen", "plan", "salvage", "episode"}),
                          "pathogen": frozenset({"check"}),
                          # Screening-algo evaluate/pool record audited
                          # evaluations/pools; summary above only reads.
                          "screening-algo": frozenset({"evaluate", "pool"}),
                          "haemoglobin": frozenset({"screen"}),  # audited
                          # Routes plan/optimise record audited plans;
                          # ``plan`` alone is a neonatal read above.
                          "routes": frozenset({"plan", "optimise"}),
                          # Exchange plan/session record audited plans
                          # and sessions; plans/sessions/summary read.
                          "exchange": frozenset({"plan", "session"}),
                          # Rostering plan records an audited roster;
                          # check/summary above only read.
                          "rostering": frozenset({"plan"}),
                          # Maintenance plan records a schedule; the
                          # neonatal plan read above only reports.
                          "maintenance": frozenset({"plan"}),
                          # Component-QC sample records an audited QC
                          # sample; audit sample only reads a cycle.
                          "component-qc": frozenset({"sample"}),
                          # Bacterial sample inoculates bottles; audit
                          # ``sample`` above only reads a cycle.
                          "bacterial-screening": frozenset({"sample"}),
                          "fractionation": frozenset({"lookback"}),
                          # Capacity plan/scenario record audited plans
                          # and deltas; summary above only reads.
                          "capacity": frozenset({"plan", "scenario"}),
                          # Shortage assess/action record audited
                          # assessments/actions; summary above reads.
                          # ``action`` alone is the committee container.
                          "shortage": frozenset({"assess", "action"}),
                          "site-eval": frozenset({"evaluate"}),
                          # Administration plan/check record audited
                          # prescriptions and bedside checks; the
                          # generic check/plan reads are other areas'.
                          "administration": frozenset({"plan", "check"}),
                          # Post-donation action quarantines units;
                          # ``action`` alone is the committee container.
                          "post-donation": frozenset({"action"})}


def minimum_role(area: str) -> Role:
    """Lowest role allowed to mutate through ``area``."""
    return Role.ADMIN if area in ADMIN_AREAS else Role.OPERATOR


def is_mutation(verbs: Iterable[str], area: str | None = None) -> bool:
    """True when any subcommand verb in the chain mutates."""
    if any(verb in MUTATION_VERBS_BY_AREA.get(area or "", frozenset()) for verb in verbs):
        return True
    reads = READ_VERBS | READ_VERBS_BY_AREA.get(area or "", frozenset())
    return any(verb not in reads for verb in verbs)


def registry_active(store: Store) -> bool:
    """True once any operator exists and enforcement applies."""
    counted = store.scalar("SELECT COUNT(*) FROM operators")
    return isinstance(counted, int) and counted > 0


def require_permission(store: Store, actor: str, area: str) -> Operator | None:
    """Refuse ``actor`` mutating through ``area`` without the role.

    Returns None while the registry is empty (enforcement off, the
    documented bootstrap state) and the operator otherwise. A blank
    actor is left to the mutation itself, which refuses it with
    ``blank_actor`` (exit 2) as before.
    """
    if not registry_active(store) or not actor.strip():
        return None
    operator = OperatorStore(store).find_operator(actor.strip())
    needed = minimum_role(area)
    if operator is None or not operator.active or not operator.role.meets(needed):
        block(f"actor {actor.strip()} may not perform {area} mutations; "
              f"an active {needed.value} is required", "permission_denied")
    return operator


def enforce_cli_mutation(store: Store, area: str, verbs: Iterable[str], actor: str) -> None:
    """CLI entry point: check the role only for mutating commands."""
    if is_mutation(verbs, area):
        require_permission(store, actor, area)


class OperatorStore(Repository):
    """Operators over a shared store; one transaction per mutation."""

    def find_operator(self, actor: str) -> Operator | None:
        row = self._query_one("SELECT * FROM operators WHERE actor = ?", (actor,))
        return None if row is None else from_row(Operator, row)

    def get_operator(self, actor: str) -> Operator:
        operator = self.find_operator(actor)
        if operator is None:
            missing(f"operator {actor} is not registered", "operator_not_found")
        return operator

    def list_operators(self, *, limit: int = 100, offset: int = 0) -> tuple[Operator, ...]:
        return self._page("operators", {}, "actor", Operator, limit=limit, offset=offset)

    def add_operator(self, operator: Operator, *, actor: str) -> Operator:
        """Register an operator; the first one must be an admin.

        While the registry is empty any actor may bootstrap it (the
        audit row records who did); afterwards only an active admin
        may add operators, checked here as well as at the CLI so no
        caller can widen access by skipping the command layer.
        """
        checked = validate_operator(operator)
        with self._write(actor) as creator:
            if not registry_active(self._store):
                if checked.role is not Role.ADMIN:
                    block("the first operator must be an admin", "first_operator_must_be_admin")
            else:
                self._require_admin(creator)
            self._require_new("operators", checked.actor, "duplicate_operator")
            self._insert("operators", checked, active=1)
            self._audit_event(creator, "operator.add", checked.actor, checked.role.value)
        return self.get_operator(checked.actor)

    def deactivate_operator(self, actor_name: str, *, actor: str) -> Operator:
        """Deactivate an operator; the last active admin stays.

        Deactivation is one-way through this surface: a name that
        left is never silently reused, so audit history stays
        unambiguous. Register a new name instead.
        """
        with self._write(actor) as changer:
            self._require_admin(changer)
            current = self.get_operator(actor_name.strip())
            if not current.active:
                block(f"operator {current.actor} is already inactive", "operator_inactive")
            if current.role is Role.ADMIN and self._active_admins() <= 1:
                block("the last active admin cannot be deactivated", "last_admin")
            self._update("operators", current.actor, {"active": 0})
            self._audit_event(changer, "operator.deactivate", current.actor, current.role.value)
        return self.get_operator(current.actor)

    def _require_admin(self, actor: str) -> None:
        require_permission(self._store, actor, "operator")

    def _active_admins(self) -> int:
        return self._count(
            "SELECT COUNT(*) FROM operators WHERE role = ? AND active = 1", (Role.ADMIN.value,))
