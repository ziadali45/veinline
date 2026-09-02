"""Thin command-line layer: parse, call, format.

Business rules live in the domain modules and persistence in the
repositories; command-area modules under this package only translate
arguments into calls and results into text or JSON, applying the
exit-code contract from ``veinline.errors``. This module owns the
top-level parser, the area registry, and dispatch.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from veinline import __version__
from veinline.cli import (
    accreditation_cli,
    administration_cli,
    antibody_cli,
    apheresis_cli,
    appointments_cli,
    audit_cli,
    audit_dataset_cli,
    autologous_cli,
    backup_cli,
    bacterial_cli,
    billing_cli,
    capacity_cli,
    cold_chain_cli,
    committee_cli,
    compat_cli,
    competency_cli,
    component_cli,
    component_qc_cli,
    consent_cli,
    consumables_cli,
    counselling_cli,
    custody_cli,
    data_cli,
    directed_cli,
    discrepancy_cli,
    dispatch_cli,
    donation_cli,
    donor_cli,
    donor_panel_cli,
    donor_safety_cli,
    eligibility_cli,
    eqa_cli,
    exchange_cli,
    ferritin_cli,
    forecast_adv_cli,
    fractionation_cli,
    genotype_cli,
    haemoglobin_cli,
    haemovigilance_cli,
    health_cli,
    hla_cli,
    hospital_cli,
    inventory_cli,
    inventory_opt_cli,
    iron_program_cli,
    logistics_cli,
    maintenance_cli,
    modification_cli,
    mtp_cli,
    neonatal_cli,
    operator_cli,
    order_cli,
    pathogen_cli,
    pbm_cli,
    phenotype_cli,
    post_donation_cli,
    qc_cli,
    quality_cli,
    rare_blood_cli,
    reaction_cli,
    reactions_cli,
    recall_campaign_cli,
    recipient_cli,
    recruitment_cli,
    remote_issue_cli,
    reporting_cli,
    retention_cli,
    rostering_cli,
    routes_cli,
    screening_algo_cli,
    screening_cli,
    session_cli,
    shortage_cli,
    site_eval_cli,
    sla_cli,
    stemcell_cli,
    testing_cli,
    therapeutic_cli,
    thresholds_cli,
    transfer_cli,
    wastage_cli,
)
from veinline.cli.common import Area, PureArea, emit
from veinline.errors import StorageError, VeinlineError
from veinline.observability import capture_unhandled, init_error_tracking
from veinline.roles import enforce_cli_mutation
from veinline.store import Store

# Command areas register here; adding an area is one module plus one
# entry in this tuple, never surgery on the dispatcher.
AREAS: tuple[Area, ...] = (
    administration_cli.AREA,
    donor_cli.AREA, compat_cli.AREA, session_cli.AREA, donation_cli.AREA, component_cli.AREA,
    reaction_cli.AREA, inventory_cli.AREA, testing_cli.AREA, hospital_cli.AREA, order_cli.AREA,
    dispatch_cli.AREA, *recipient_cli.AREAS, phenotype_cli.AREA,
    post_donation_cli.AREA, genotype_cli.AREA,
    haemovigilance_cli.AREA,
    apheresis_cli.AREA, quality_cli.AREA, qc_cli.AREA, reporting_cli.AREA,
    operator_cli.AREA, backup_cli.AREA, data_cli.AREA, billing_cli.AREA,
    recruitment_cli.AREA, retention_cli.AREA, logistics_cli.AREA,
    screening_cli.AREA,
    *consumables_cli.AREAS, transfer_cli.AREA, competency_cli.AREA, neonatal_cli.AREA,
    audit_cli.AREA,
    stemcell_cli.AREA,
    therapeutic_cli.AREA,
    ferritin_cli.AREA,
    pbm_cli.AREA,
    mtp_cli.AREA,
    eqa_cli.AREA,
    custody_cli.AREA,
    health_cli.AREA,
    counselling_cli.AREA,
    pathogen_cli.AREA,
    accreditation_cli.AREA,
    hla_cli.AREA,
    wastage_cli.AREA,
    reactions_cli.AREA,
    screening_algo_cli.AREA,
    haemoglobin_cli.AREA,
    inventory_opt_cli.AREA,
    forecast_adv_cli.AREA,
    routes_cli.AREA,
    exchange_cli.AREA,
    rare_blood_cli.AREA,
    rostering_cli.AREA,
    donor_safety_cli.AREA,
    appointments_cli.AREA,
    maintenance_cli.AREA,
    audit_dataset_cli.AREA,
    iron_program_cli.AREA,
    cold_chain_cli.AREA,
    sla_cli.AREA,
    component_qc_cli.AREA,
    eligibility_cli.AREA,
    committee_cli.AREA,
    donor_panel_cli.AREA,
    fractionation_cli.AREA,
    capacity_cli.AREA,
    shortage_cli.AREA,
    recall_campaign_cli.AREA,
    thresholds_cli.AREA,
    site_eval_cli.AREA,
    consent_cli.AREA,
    remote_issue_cli.AREA,
    autologous_cli.AREA,
    directed_cli.AREA,
    antibody_cli.AREA,
    modification_cli.AREA,
    discrepancy_cli.AREA,
    bacterial_cli.AREA,
)


def build_parser() -> argparse.ArgumentParser:
    description = "Operations CLI for a blood transfusion service."
    parser = argparse.ArgumentParser(prog="veinline", description=description)
    parser.add_argument("--version", action="version", version=f"veinline {__version__}")
    parser.add_argument("--db", default="veinline.db", help="database file (default: %(default)s)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    actor_help = "who is performing a mutation; required for writes and audited"
    parser.add_argument("--actor", default="", help=actor_help)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create or migrate the database")
    for area in AREAS:
        area.register(sub)
    return parser


def _run_init(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    payload = {"db": args.db, "schema_version": store.schema_version}
    text = f"database ready at {args.db} (schema {store.schema_version})"
    return emit(args, payload, text=text, out=out)


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    errors = stream if out is not None else sys.stderr
    try:
        # Opt-in via VEINLINE_SENTRY_DSN; a no-op when unset, and a
        # coded error when set to a malformed DSN.
        init_error_tracking()
        if args.command == "init":
            with Store(Path(args.db)) as store:
                return _run_init(args, store, stream)
        area = next(item for item in AREAS if args.command == item.name)
        if isinstance(area, PureArea):
            return area.run(args, stream)
        with Store(Path(args.db)) as store:
            verbs = [str(value) for key, value in vars(args).items()
                     if key.endswith("_command") and isinstance(value, str)]
            enforce_cli_mutation(store, area.name, verbs, args.actor)
            return area.run(args, store, stream)
    except VeinlineError as exc:
        return _report_error(args, exc, stream, errors)
    except sqlite3.Error as exc:
        # A raw database failure is an environment problem (exit 2),
        # never a traceback: the operator gets the stable code and the
        # database's own message.
        return _report_error(args, StorageError(f"database error: {exc}"), stream, errors)
    except Exception as exc:  # unhandled: a bug, not a coded answer
        # Captured to Sentry only when the operator opted in via
        # VEINLINE_SENTRY_DSN; either way the operator gets a stable
        # coded exit instead of a raw traceback.
        capture_unhandled(exc)
        unexpected = VeinlineError(
            f"unexpected {type(exc).__name__}: {exc}", code="internal_error")
        return _report_error(args, unexpected, stream, errors)


def _report_error(args: argparse.Namespace, exc: VeinlineError, stream: TextIO,
                  errors: TextIO) -> int:
    """JSON errors go to the output stream; text errors to stderr.

    When the caller injects ``out`` (tests, embedders) both go there,
    so nothing escapes to the real stderr behind the caller's back.
    """
    if args.json:
        payload = {"error": exc.code, "message": exc.message}
        stream.write(json.dumps(payload, sort_keys=True) + "\n")
    else:
        errors.write(f"error [{exc.code}]: {exc.message}\n")
    return exc.exit_status


if __name__ == "__main__":
    raise SystemExit(main())
