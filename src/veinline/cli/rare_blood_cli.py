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
from veinline.rare_blood_store import RareBloodStore, RareDonorHit, RegistrySummary
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, parse_datetime, utc_now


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
    entry_payload = render_values(entry)
    entry_payload["definition"] = _definition_payload(entry.definition)
    entry_payload["contactable"] = entry.contactable
    return entry_payload


def _hit_payload(hit: RareDonorHit) -> dict[str, object]:
    return {**_registration_payload(hit.registration),
            "blood_group": hit.blood_group.value, "active": hit.active,
            "extra_negatives": hit.extra_negatives}


def _unit_payload(unit: rb.FrozenRareUnit) -> dict[str, object]:
    unit_payload = render_values(unit)
    unit_payload["glycerol_pct"] = cli.fraction_payload(unit.glycerol_pct, decimal=True)
    unit_payload["storage_celsius"] = cli.fraction_payload(
        unit.storage_celsius, decimal=True)
    unit_payload["definition"] = _definition_payload(unit.definition)
    return unit_payload


def _exact(text: str | None, field: str) -> Fraction | None:
    return parse_exact_fraction(text, field) if text is not None else None


def _required_exact(text: str | None, field: str) -> Fraction:
    required_value = _exact(text, field)
    if required_value is None:
        reject(f"--{field.replace('_', '-')} is required", f"missing_{field}")
    return required_value


def _phenotype_code(args: argparse.Namespace) -> rb.RarePhenotypeCode:
    return rb.RarePhenotypeCode.parse(args.phenotype)


def _profile_or_definition(names: list[str],
                           code: rb.RarePhenotypeCode) -> tuple[str, ...]:
    """Explicit profile, or the phenotype's defining negatives."""
    return tuple(names) or rb.definition_for(code).negative_antigens


def _add_profile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--antigen", action="append", default=[],
                        help="antigen that must be negative; repeatable")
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
                       help="tested-negative antigen; repeatable")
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
    _add_freeze_thaw(commands)
    _add_request_summary(commands)


def _add_freeze_thaw(commands: cli.SubParsers) -> None:
    freeze = commands.add_parser("freeze", help="glycerolise and freeze a unit")
    freeze.add_argument("--id", required=True, help="frozen unit identifier")
    freeze.add_argument("--donor", required=True, help="registered rare donor")
    freeze.add_argument("--phenotype", required=True, help="rare phenotype code")
    freeze.add_argument("--source-unit", required=True,
                        help="originating component label")
    freeze.add_argument("--volume-ml", type=int, required=True)
    freeze.add_argument("--negative", action="append", default=[],
                        help="tested-negative antigen; repeatable")
    freeze.add_argument("--method", default="high_glycerol",
                        help="high_glycerol or low_glycerol")
    freeze.add_argument("--glycerol-pct", default=None, help="exact percent")
    freeze.add_argument("--location", required=True, help="freezer location")
    freeze.add_argument("--storage-celsius", default=None, help="exact Celsius")
    freeze.add_argument("--event-id", required=True,
                        help="glycerolisation event identifier")
    freeze.add_argument("--pre-volume-ml", type=int, default=None)
    freeze.add_argument("--post-volume-ml", type=int, default=None)
    freeze.add_argument("--expires-on", default=None,
                        help="frozen expiry date; default ten years")
    cli.add_mutation_arguments(freeze)
    thaw = commands.add_parser("thaw", help="deglycerolise and quality-check")
    thaw.add_argument("frozen_unit_id")
    thaw.add_argument("--id", required=True, help="quality check identifier")
    thaw.add_argument("--event-id", required=True,
                      help="deglycerolisation event identifier")
    thaw.add_argument("--method", default="automated_closed",
                      help="automated_closed or manual_open")
    thaw.add_argument("--pre-freeze-rbc-ml", type=int, required=True)
    thaw.add_argument("--recovered-rbc-ml", type=int, required=True)
    thaw.add_argument("--haematocrit-pct", required=True, help="exact percent")
    thaw.add_argument("--haemolysis-pct", required=True, help="exact percent")
    thaw.add_argument("--residual-glycerol-pct", required=True,
                      help="exact percent")
    thaw.add_argument("--pre-volume-ml", type=int, required=True)
    thaw.add_argument("--post-volume-ml", type=int, required=True)
    cli.add_mutation_arguments(thaw)


def _add_request_summary(commands: cli.SubParsers) -> None:
    request = commands.add_parser("request", help="record an international request")
    request.add_argument("--id", required=True, help="request identifier")
    request.add_argument("--phenotype", required=True, help="rare phenotype code")
    request.add_argument("--antigen", action="append", default=[],
                         help="antigen that must be negative; repeatable")
    request.add_argument("--blood-group", required=True, help="patient group")
    request.add_argument("--units", type=int, required=True)
    request.add_argument("--country", required=True,
                         help="requesting two-letter country code")
    request.add_argument("--centre", required=True, help="requesting centre")
    request.add_argument("--patient-ref", required=True,
                         help="opaque patient reference, never a name")
    request.add_argument("--urgency", default="routine",
                         help="routine, urgent, or emergency")
    request.add_argument("--needed-by", required=True, help=cli.DATETIME_HELP)
    cli.add_mutation_arguments(request)
    advance = commands.add_parser("request-advance",
                                  help="move a request along its workflow")
    advance.add_argument("request_id")
    advance.add_argument("--to", required=True,
                         help="searching, matched, shipped, fulfilled, "
                              "cancelled, or unfulfilled")
    advance.add_argument("--matched-unit", default=None)
    advance.add_argument("--matched-donor", default=None)
    cli.add_mutation_arguments(advance)
    summary = commands.add_parser("summary", help="registry and stock summary")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")


def _register(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    code = _phenotype_code(args)
    negatives = _profile_or_definition(args.negative, code)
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



def _check_payload(check: rb.ThawWashCheck) -> dict[str, object]:
    check_payload = render_values(check)
    for field in ("recovery_pct", "haematocrit_pct", "haemolysis_pct",
                  "residual_glycerol_pct"):
        check_payload[field] = cli.fraction_payload(getattr(check, field), decimal=True)
    return check_payload


def _freeze(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    code = _phenotype_code(args)
    method = rb.GlycerolMethod.parse(args.method)
    glycerolised_at = cli.at_moment(args)
    expires = parse_date_or_none(args.expires_on, "expires-on") or \
        rb.derive_frozen_expiry(glycerolised_at)
    donor = store.get_donor(args.donor)
    unit = rb.FrozenRareUnit(
        frozen_unit_id=args.id, donor_id=args.donor, phenotype_code=code,
        blood_group=donor.blood_group,
        negative_antigens=_profile_or_definition(args.negative, code),
        source_unit_id=args.source_unit, volume_ml=args.volume_ml,
        glycerol_method=method,
        glycerol_pct=_exact(args.glycerol_pct, "glycerol_pct")
        or method.nominal_pct,
        storage_location=args.location,
        storage_celsius=_exact(args.storage_celsius, "storage_celsius")
        or (Fraction(-80) if method is rb.GlycerolMethod.HIGH_GLYCEROL
            else Fraction(-150)),
        status=rb.FrozenUnitStatus.FROZEN, glycerolised_at=glycerolised_at,
        frozen_expires_on=expires, thawed_at=None, post_thaw_expires_at=None,
        actor=args.actor, notes=args.notes)
    stored = RareBloodStore(store).freeze_unit(
        unit, event_id=args.event_id,
        pre_volume_ml=args.pre_volume_ml or args.volume_ml,
        post_volume_ml=args.post_volume_ml or args.volume_ml, actor=args.actor)
    text = (f"{stored.frozen_unit_id}\t{stored.definition.label}"
            f"\t{stored.blood_group.value}\tfrozen at {stored.storage_location}"
            f"\texpires {stored.frozen_expires_on.isoformat()}")
    return cli.emit(args, {"frozen_unit": _unit_payload(stored)}, text, out)


def _thaw(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result = RareBloodStore(store).thaw_unit(
        args.frozen_unit_id, check_id=args.id, event_id=args.event_id,
        wash_method=rb.WashMethod.parse(args.method),
        thawed_at=cli.at_moment(args),
        pre_freeze_rbc_ml=args.pre_freeze_rbc_ml,
        recovered_rbc_ml=args.recovered_rbc_ml,
        haematocrit_pct=_required_exact(args.haematocrit_pct, "haematocrit_pct"),
        haemolysis_pct=_required_exact(args.haemolysis_pct, "haemolysis_pct"),
        residual_glycerol_pct=_required_exact(
            args.residual_glycerol_pct, "residual_glycerol_pct"),
        pre_volume_ml=args.pre_volume_ml, post_volume_ml=args.post_volume_ml,
        actor=args.actor, notes=args.notes)
    payload: dict[str, object] = {
        "frozen_unit": _unit_payload(result.unit),
        "check": _check_payload(result.check),
        "event": render_values(result.event),
        "passed": result.check.passed,
    }
    verdict = "passed" if result.check.passed else \
        "failed " + ",".join(result.check.reason_codes)
    text = (f"{result.unit.frozen_unit_id}\t{result.unit.status.value}"
            f"\trecovery {result.check.recovery_pct}%\t{verdict}"
            f"\texpires {result.check.expires_at.isoformat()}")
    cli.emit(args, payload, text, out)
    return 0 if result.check.passed else 1



def _request_payload(request: rb.InternationalRareRequest,
                     assessed: rb.FulfilmentAssessment) -> dict[str, object]:
    return {
        "request": render_values(request),
        "definition": _definition_payload(request.definition),
        "assessment": render_values(assessed),
        "can_fulfil_locally": assessed.can_fulfil_locally,
        "lead_time_hours": cli.fraction_payload(
            request.lead_time_hours(request.requested_at), decimal=True),
        "within_target": request.within_target(),
    }


def _request(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    code = _phenotype_code(args)
    programme = RareBloodStore(store)
    created = programme.create_request(rb.InternationalRareRequest(
        request_id=args.id, phenotype_code=code,
        required_antigens=_profile_or_definition(args.antigen, code),
        blood_group=BloodGroup.parse(args.blood_group), units_needed=args.units,
        requesting_country=args.country, requesting_centre=args.centre,
        patient_ref=args.patient_ref,
        urgency=rb.RequestUrgency.parse(args.urgency),
        status=rb.RequestStatus.SUBMITTED, requested_at=cli.at_moment(args),
        needed_by=parse_datetime(args.needed_by, "needed-by"),
        matched_frozen_unit_id=None, matched_donor_id=None, actor=args.actor,
        notes=args.notes), actor=args.actor)
    assessed = programme.request_assessment(created, on=created.requested_at.date())
    text = (f"{created.request_id}\t{created.definition.label}"
            f"\t{created.blood_group.value} x{created.units_needed}"
            f"\t{created.status.value}\t{assessed.recommendation}"
            f"\tshortfall {assessed.shortfall}")
    cli.emit(args, _request_payload(created, assessed), text, out)
    return 0 if assessed.can_fulfil_locally else 1


def _advance(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    programme = RareBloodStore(store)
    moved = programme.advance_request(
        args.request_id, rb.RequestStatus.parse(args.to), actor=args.actor,
        matched_frozen_unit_id=args.matched_unit,
        matched_donor_id=args.matched_donor, at=cli.at_moment(args))
    assessed = programme.request_assessment(moved, on=utc_now().date())
    text = (f"{moved.request_id}\t{moved.definition.label}\t{moved.status.value}"
            f"\tunit {moved.matched_frozen_unit_id or '-'}"
            f"\tdonor {moved.matched_donor_id or '-'}")
    return cli.emit(args, _request_payload(moved, assessed), text, out)


def _summary_payload(summary: RegistrySummary) -> dict[str, object]:
    summary_payload = render_values(summary)
    summary_payload["by_phenotype"] = [
        {**render_values(item),
         "label": rb.definition_for(item.code).label,
         "frequency": cli.fraction_payload(
             rb.definition_for(item.code).frequency, decimal=True)}
        for item in summary.by_phenotype]
    summary_payload["thaw_pass_rate"] = cli.fraction_payload(
        summary.thaw_pass_rate, decimal=True)
    summary_payload["mean_recovery_pct"] = cli.fraction_payload(
        summary.mean_recovery_pct, decimal=True)
    summary_payload["action_needed"] = summary.action_needed
    summary_payload["definitions"] = [_definition_payload(definition)
                              for definition in rb.RARE_PHENOTYPES]
    return summary_payload


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = RareBloodStore(store).registry_summary(
        on=parse_date_or_none(args.on, "on"))
    lines = [f"donors {summary.registered_donors}\tactive {summary.active_donors}"
             f"\tfrozen {summary.frozen_units}\tthawed {summary.thawed_units}"
             f"\topen requests {summary.open_requests}"]
    lines += [f"{rb.definition_for(item.code).label}\tdonors {item.donors}"
              f"\tfrozen {item.frozen_units}"
              f"\tfrequency {rb.definition_for(item.code).frequency}"
              for item in summary.by_phenotype if item.donors or item.frozen_units]
    if summary.thaw_checks:
        lines.append(f"thaw checks {summary.thaw_checks}"
                     f"\tpass rate {summary.thaw_pass_rate}"
                     f"\tmean recovery {summary.mean_recovery_pct}%")
    cli.emit(args, _summary_payload(summary), "\n".join(lines), out)
    return 1 if summary.action_needed else 0


AREA = cli.DbArea("rare-blood", register, cli.area_run(
    {"register": _register, "search": _search, "freeze": _freeze,
     "thaw": _thaw, "request": _request, "request-advance": _advance,
     "summary": _summary}, "rare-blood_command"))
