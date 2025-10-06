"""Rare blood commands: register, search, freeze, thaw, request, summary.

Exit 1 carries the payload for a search with no match, a thaw that
fails its quality check, a request local stock cannot cover, and a
summary needing action; unusable input exits 2. Frequencies and
recovery percentages travel as exact fractions beside a rounded
decimal, never as floats.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import rare_blood as rb
from veinline.blood import BloodGroup
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.lab_qc import parse_exact_fraction
from veinline.rare_blood_store import RareBloodStore, RareDonorHit
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now


def _definition_payload(definition: rb.RarePhenotypeDefinition) -> dict[str, object]:
    return {
        "code": definition.code.value, "label": definition.label,
        "system": definition.system,
        "negative_antigens": list(definition.negative_antigens),
        "antibody": definition.antibody, "tier": definition.tier,
        "frequency": cli.fraction_payload(definition.frequency, decimal=True),
        "percent": cli.fraction_payload(definition.percent, decimal=True),
        "per_million": cli.fraction_payload(definition.per_million, decimal=True),
        "one_in": cli.fraction_payload(definition.one_in, decimal=True),
    }


def _registration_payload(entry: rb.RareDonorRegistration) -> dict[str, object]:
    payload = render_values(entry)
    payload["definition"] = _definition_payload(entry.definition)
    payload["contactable"] = entry.contactable
    return payload


def _hit_payload(hit: RareDonorHit) -> dict[str, object]:
    return {**_registration_payload(hit.registration),
            "blood_group": hit.blood_group.value, "active": hit.active,
            "extra_negatives": hit.extra_negatives}


def _unit_payload(unit: rb.FrozenRareUnit) -> dict[str, object]:
    payload = render_values(unit)
    payload["glycerol_pct"] = cli.fraction_payload(unit.glycerol_pct, decimal=True)
    payload["storage_celsius"] = cli.fraction_payload(
        unit.storage_celsius, decimal=True)
    payload["definition"] = _definition_payload(unit.definition)
    return payload


def _exact(text: str | None, field: str) -> Fraction | None:
    return parse_exact_fraction(text, field) if text is not None else None


def _required_exact(text: str | None, field: str) -> Fraction:
    value = _exact(text, field)
    if value is None:
        reject(f"--{field.replace('_', '-')} is required", f"missing_{field}")
    return value


def _add_profile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--antigen", action="append", default=[],
                        help="required antigen-negative; repeat per antigen")
    parser.add_argument("--phenotype", default=None,
                        help="rare phenotype code, e.g. rh_null, bombay, "
                             "jr_a_negative, vel_negative")


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "rare-blood",
                                 "rare phenotypes, registry, frozen stock")
    entry = commands.add_parser("register", help="register a rare donor")
    entry.add_argument("--donor", required=True, help="registered donor identifier")
    entry.add_argument("--phenotype", required=True,
                       help="rare phenotype code, e.g. jr_a_negative")
    entry.add_argument("--negative", action="append", default=[],
                       help="antigen tested negative; repeat per antigen")
    entry.add_argument("--country", required=True, help="two-letter country code")
    entry.add_argument("--centre", required=True, help="registering centre")
    entry.add_argument("--status", default="active",
                       help="active, paused, or withdrawn")
    entry.add_argument("--consent-contact", action="store_true",
                       help="donor consents to recall contact")
    entry.add_argument("--consent-international", action="store_true",
                       help="donor consents to international profile sharing")
    entry.add_argument("--registered-on", default=None, help="date, YYYY-MM-DD")
    cli.add_notes_argument(entry)
    search = commands.add_parser("search", help="search donors and frozen units")
    _add_profile_arguments(search)
    search.add_argument("--blood-group", default=None,
                        help="patient blood group; compatible matches only")
    search.add_argument("--on", default=None, help="activity date, YYYY-MM-DD")
    search.add_argument("--include-inactive", action="store_true",
                        help="include paused/withdrawn/deferred donors")
    cli.add_page_arguments(search)


def _register(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    code = rb.RarePhenotypeCode.parse(args.phenotype)
    negatives = tuple(args.negative) or rb.definition_for(code).negative_antigens
    entry = rb.RareDonorRegistration(
        donor_id=args.donor, phenotype_code=code, negative_antigens=negatives,
        country_code=args.country, centre=args.centre,
        status=rb.RegistryStatus.parse(args.status),
        consent_contact=args.consent_contact,
        consent_international=args.consent_international,
        registered_on=parse_date_or_none(args.registered_on, "registered-on")
        or utc_now().date(), actor=args.actor, notes=args.notes)
    stored = RareBloodStore(store).register_donor(entry, actor=args.actor)
    text = (f"{stored.donor_id}\t{stored.definition.label}\t{stored.country_code}"
            f"\tnegative {','.join(stored.negative_antigens)}"
            f"\t{stored.status.value}"
            f"\tfrequency {stored.definition.frequency}")
    return cli.emit(args, {"registration": _registration_payload(stored)}, text, out)


def _search(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    code = cli.parse_or_none(rb.RarePhenotypeCode, args.phenotype)
    required = tuple(args.antigen)
    if code is not None and not required:
        required = rb.definition_for(code).negative_antigens
    patient = cli.parse_or_none(BloodGroup, args.blood_group)
    result = RareBloodStore(store).search_profile(
        required, phenotype_code=code, patient_group=patient,
        on=parse_date_or_none(args.on, "on"),
        include_inactive=args.include_inactive, **cli.page_kwargs(args))
    payload: dict[str, object] = {
        "required_antigens": list(result.required_antigens),
        "phenotype": code.value if code else None,
        "definition": (_definition_payload(rb.definition_for(code))
                       if code else None),
        "blood_group": patient.value if patient else None,
        "donors": [_hit_payload(hit) for hit in result.donors],
        "donor_count": len(result.donors),
        "frozen_units": [_unit_payload(unit) for unit in result.frozen_units],
        "frozen_unit_count": len(result.frozen_units),
        "found": result.found,
    }
    lines = [f"{hit.registration.donor_id}\t{hit.blood_group.value}"
             f"\t{hit.registration.definition.label}"
             f"\t{'active' if hit.active else 'inactive'}"
             f"\tnegative {','.join(hit.registration.negative_antigens)}"
             for hit in result.donors]
    lines += [f"{unit.frozen_unit_id}\t{unit.blood_group.value}\tfrozen"
              f"\t{unit.definition.label}\texpires "
              f"{unit.frozen_expires_on.isoformat()}"
              for unit in result.frozen_units]
    cli.emit(args, payload, "\n".join(lines) or "no matching rare donors or units",
             out)
    return 0 if result.found else 1


AREA = cli.DbArea("rare-blood", register, cli.area_run(
    {"register": _register, "search": _search}, "rare-blood_command"))
