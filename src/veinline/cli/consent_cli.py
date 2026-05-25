"""Donor consent commands: grant, withdraw, summary.

``grant`` records one scope on its current form version and
``withdraw`` withdraws the live grant for one scope, naming the
exact operational effects; both are audited mutations answering with
the donor's whole standing. ``summary`` reads one donor or the
registered page. Every command exits 1 while a required-coverage
gap stands in what it reports, with the full payload printed either
way; bad input exits 2.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import consent as co
from veinline.cli import common as cli
from veinline.consent_store import ConsentStore, ConsentSummary
from veinline.records import render_values
from veinline.store import Store

_fraction = cli.decimal_fraction_payload
_SCOPES = ", ".join(scope.value for scope in co.ConsentScope)


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "consent", "donor consent management")
    grant = commands.add_parser(
        "grant", help="grant one scope; exit 1 while a coverage gap stands")
    grant.add_argument("donor_id")
    grant.add_argument("--id", required=True, help="unique grant identifier")
    grant.add_argument("--scope", required=True, help=_SCOPES)
    grant.add_argument("--method", default="in_person",
                       help="in_person, paper, online, or phone")
    grant.add_argument("--form-version", type=int, default=None,
                       help="form version signed (default: current)")
    cli.add_mutation_arguments(grant)
    withdraw = commands.add_parser(
        "withdraw", help="withdraw one scope; exit 1 while a coverage gap stands")
    withdraw.add_argument("donor_id")
    withdraw.add_argument("--id", required=True, help="unique withdrawal identifier")
    withdraw.add_argument("--scope", required=True, help=_SCOPES)
    withdraw.add_argument("--reason", required=True, help="why consent is withdrawn")
    cli.add_mutation_arguments(withdraw)
    summary = commands.add_parser(
        "summary", help="consent coverage; exit 1 while any gap stands")
    summary.add_argument("donor_id", nargs="?", default=None, help="one donor's standing")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD (default today)")
    cli.add_page_arguments(summary)


def _scope_payload(standing: co.ScopeConsent) -> dict[str, object]:
    grant, withdrawal = standing.grant, standing.withdrawal
    return {
        "status": standing.status.value, "covered": standing.covered,
        "grant_id": grant.grant_id if grant else None,
        "form_version": grant.form_version if grant else None,
        "current_form_version": co.current_form(standing.scope).version,
        "method": grant.method.value if grant else None,
        "granted_on": cli.iso_or_none(grant.granted_on if grant else None),
        "expires_on": cli.iso_or_none(grant.expires_on if grant else None),
        "days_to_expiry": standing.days_to_expiry,
        "withdrawn_on": cli.iso_or_none(withdrawal.withdrawn_on if withdrawal else None),
        "reconsent_trigger": standing.reconsent_trigger,
        "withdrawal_effects": list(withdrawal.effects) if withdrawal else [],
    }


def _donor_payload(judged: co.DonorConsent) -> dict[str, object]:
    return {
        "donor_id": judged.donor_id, "as_of": judged.as_of.isoformat(),
        "required_coverage": _fraction(judged.required_coverage),
        "scope_coverage": _fraction(judged.scope_coverage),
        "coverage_gaps": list(judged.coverage_gaps), "coverage_gap": judged.coverage_gap,
        "can_donate": judged.can_donate,
        "contact_channels": [scope.value for scope in judged.contact_channels],
        "reconsent_triggers": list(judged.reconsent_triggers),
        "scopes": {item.scope.value: _scope_payload(item) for item in judged.scopes},
    }


def _donor_text(judged: co.DonorConsent) -> str:
    states = " ".join(f"{item.scope.value}={item.status.value}" for item in judged.scopes)
    return (f"{judged.donor_id}\tas of {judged.as_of.isoformat()}"
            f"\trequired coverage {judged.required_coverage}"
            f"\tscope coverage {judged.scope_coverage}"
            f"\tgaps {','.join(judged.coverage_gaps) or '-'}"
            f"\tcan donate {judged.can_donate}\t{states}")


def _emit_donor(args: argparse.Namespace, judged: co.DonorConsent, out: TextIO,
                extra: dict[str, object] | None = None) -> int:
    cli.emit(args, {**_donor_payload(judged), **(extra or {})}, _donor_text(judged), out)
    return 1 if judged.coverage_gap else 0


def _grant(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    grant = co.make_grant(args.id, args.donor_id, co.ConsentScope.parse(args.scope),
                          granted_on=at.date(), actor=args.actor,
                          method=co.ConsentMethod.parse(args.method),
                          form_version=args.form_version, notes=args.notes)
    judged = ConsentStore(store).grant(grant, at=at, actor=args.actor)
    return _emit_donor(args, judged, out, {"grant": render_values(grant)})


def _withdraw(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    at = cli.at_moment(args)
    withdrawal, judged = ConsentStore(store).withdraw(
        args.id, args.donor_id, co.ConsentScope.parse(args.scope),
        reason=args.reason, at=at, actor=args.actor, notes=args.notes)
    extra: dict[str, object] = {"withdrawal": render_values(withdrawal),
             "withdrawal_effects": list(withdrawal.effects)}
    return _emit_donor(args, judged, out, extra)


def _summary_payload(summary: ConsentSummary) -> dict[str, object]:
    return {
        "as_of": summary.as_of.isoformat(), "count": summary.donors,
        "donors": [_donor_payload(item) for item in summary.standings],
        "fully_covered_donors": summary.fully_covered_donors,
        "gap_donors": list(summary.gap_donors), "coverage_gap": summary.coverage_gap,
        "required_coverage": _fraction(summary.required_coverage),
        "scope_coverage": {scope.value: _fraction(summary.scope_coverage(scope))
                           for scope in co.ConsentScope},
        "expiring_soon": list(summary.expiring_soon),
        "reconsent_triggers": list(summary.reconsent_triggers),
    }


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    consents, on = ConsentStore(store), cli.on_date(args)
    if args.donor_id:
        return _emit_donor(args, consents.standing(args.donor_id, as_of=on), out)
    summary = consents.summary(as_of=on, **cli.page_kwargs(args))
    header = (f"donors {summary.donors}\tfully covered {summary.fully_covered_donors}"
              f"\tgap donors {','.join(summary.gap_donors) or '-'}"
              f"\trequired coverage {summary.required_coverage}"
              f"\texpiring soon {','.join(summary.expiring_soon) or '-'}")
    lines = [header, *(_donor_text(item) for item in summary.standings)]
    cli.emit(args, _summary_payload(summary),
             "\n".join(lines) if summary.standings else "no donors", out)
    return 1 if summary.coverage_gap else 0


AREA = cli.DbArea("consent", register, cli.area_run(
    {"grant": _grant, "withdraw": _withdraw, "summary": _summary}, "consent_command"))
