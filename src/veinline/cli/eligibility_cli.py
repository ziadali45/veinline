"""Advanced donor eligibility commands: assess, medications, summary.

``assess`` records one advanced assessment (named medications,
malaria travel, body art, pregnancy/breastfeeding, cardiovascular
criteria, IRA questionnaire), exiting 1 with the full payload when
deferred or needing review. ``medications``/``summary`` are reads;
``summary`` exits 1 while any latest assessment defers its donor.
Unusable input exits 2 with a stable code.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from veinline import eligibility_adv as adv
from veinline.cli import common as cli
from veinline.eligibility_adv_store import EligibilityAdvStore, RecordedAssessment
from veinline.failures import reject
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date, parse_date_or_none


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(
        sub, "eligibility", "advanced donor eligibility assessment")
    assess = commands.add_parser("assess", help="record an advanced assessment")
    assess.add_argument("donor_id")
    assess.add_argument("--id", required=True, help="unique assessment identifier")
    assess.add_argument("--on", default=None, help="assessment date, YYYY-MM-DD")
    assess.add_argument("--platelets", action="store_true",
                        help="assess for platelet donation")
    assess.add_argument("--medication", action="append", default=[],
                        help="CODE:YYYY-MM-DD or CODE:still-taking, repeatable")
    assess.add_argument("--travel", action="append", default=[],
                        help="REGION:RETURN:NIGHTS[:fever]"
                        "[:prophylaxis-incomplete], repeatable")
    for flag in ("tattoo", "piercing", "permanent-makeup"):
        assess.add_argument(f"--{flag}", action="append", default=[],
                            help="YYYY-MM-DD:licensed|unlicensed"
                            + ("[:mucosal]" if flag == "piercing" else "")
                            + ", repeatable")
    assess.add_argument("--pregnant", action="store_true")
    assess.add_argument("--delivered", default=None, help="YYYY-MM-DD:vaginal|caesarean")
    assess.add_argument("--pregnancy-ended", default=None, help="YYYY-MM-DD:WEEKS")
    assess.add_argument("--breastfeeding", action="store_true")
    assess.add_argument("--weaned", default=None, help="date breastfeeding ended")
    assess.add_argument("--systolic", type=int, default=None, help="mmHg")
    assess.add_argument("--diastolic", type=int, default=None, help="mmHg")
    assess.add_argument("--pulse", type=int, default=None, help="bpm")
    assess.add_argument("--athlete", action="store_true",
                        help="trained athlete (lower pulse floor)")
    assess.add_argument("--cardio-history", action="append", default=[],
                        help="cardiovascular history code, repeatable")
    assess.add_argument("--cardio-event", default=None,
                        help="date of the latest cardiac procedure/episode")
    assess.add_argument("--ira", action="append", default=[],
                        help="IRA yes-answer code, repeatable")
    assess.add_argument("--last-exposure", default=None,
                        help="last IRA exposure date, YYYY-MM-DD")
    cli.add_notes_argument(assess)
    medications = commands.add_parser("medications", help="list the medication database")
    medications.add_argument("--category", default=None,
                             help="teratogen, anticoagulant, antiplatelet, "
                             "immunosuppressant, antibiotic, other")
    summary = commands.add_parser("summary", help="current eligibility standing")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")


def _parts(text: str, field: str, minimum: int, maximum: int) -> list[str]:
    parts = [part.strip() for part in text.split(":")]
    if not minimum <= len(parts) <= maximum or not all(parts):
        reject(f"{field} {text!r} is not in the documented form", f"bad_{field}")
    return parts


def _whole(text: str, field: str) -> int:
    try:
        return int(text)
    except ValueError:
        reject(f"{field} value {text!r} is not a whole number", f"bad_{field}")


def _medication(text: str) -> adv.MedicationUseAdv:
    code, when = _parts(text, "medication", 2, 2)
    if when == "still-taking":
        return adv.MedicationUseAdv(code, still_taking=True)
    return adv.MedicationUseAdv(code, parse_date(when, "medication"))


def _travel(text: str) -> adv.TravelInput:
    parts = _parts(text, "travel", 3, 5)
    flags = parts[3:]
    unknown = [flag for flag in flags if flag not in ("fever", "prophylaxis-incomplete")]
    if unknown or len(set(flags)) != len(flags):
        reject(f"travel flags {flags} are not fever/prophylaxis-incomplete", "bad_travel")
    return adv.TravelInput(parts[0], parse_date(parts[1], "travel"),
                           _whole(parts[2], "travel"), "fever" in flags,
                           "prophylaxis-incomplete" not in flags)


def _body_art(kind: adv.BodyArtKind, text: str) -> adv.BodyArtInput:
    day, setting, *flags = _parts(text, "body_art", 2, 3)
    if setting not in ("licensed", "unlicensed"):
        reject(f"body-art setting {setting!r} is not licensed/unlicensed",
               "bad_body_art")
    if flags and flags[0] != "mucosal":
        reject(f"body-art flag {flags[0]!r} is not mucosal", "bad_body_art")
    return adv.BodyArtInput(kind, parse_date(day, "body_art"),
                            setting == "licensed", bool(flags))


def _reproductive(args: argparse.Namespace) -> adv.ReproductiveInput:
    delivered_on, mode = None, ""
    if args.delivered:
        day, mode = _parts(args.delivered, "delivered", 2, 2)
        delivered_on = parse_date(day, "delivered")
    ended_on, weeks = None, None
    if args.pregnancy_ended:
        day, weeks_text = _parts(args.pregnancy_ended, "pregnancy_ended", 2, 2)
        ended_on, weeks = parse_date(day, "pregnancy-ended"), _whole(
            weeks_text, "pregnancy_ended")
    return adv.ReproductiveInput(
        pregnant=args.pregnant, delivered_on=delivered_on, delivery_mode=mode,
        pregnancy_ended_on=ended_on, gestation_weeks=weeks,
        breastfeeding=args.breastfeeding,
        weaned_on=parse_date_or_none(args.weaned, "weaned"))


def _entry(args: argparse.Namespace) -> adv.AdvInput:
    body_art = tuple(
        _body_art(kind, text)
        for kind, texts in ((adv.BodyArtKind.TATTOO, args.tattoo),
                            (adv.BodyArtKind.PIERCING, args.piercing),
                            (adv.BodyArtKind.PERMANENT_MAKEUP, args.permanent_makeup))
        for text in texts)
    return adv.AdvInput(
        medications=tuple(_medication(text) for text in args.medication),
        travel=tuple(_travel(text) for text in args.travel), body_art=body_art,
        reproductive=_reproductive(args),
        cardio=adv.CardioInput(args.systolic, args.diastolic, args.pulse,
                               args.athlete, tuple(args.cardio_history),
                               parse_date_or_none(args.cardio_event, "cardio-event")),
        ira_answers=tuple(args.ira),
        last_exposure_on=parse_date_or_none(args.last_exposure, "last-exposure"),
        for_platelets=args.platelets)


def _assess(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    result: RecordedAssessment = EligibilityAdvStore(store).record_assessment(
        args.id, args.donor_id, _entry(args), on=cli.on_date(args),
        notes=args.notes, actor=args.actor)
    record, decision = result.record, result.decision
    payload: dict[str, object] = {
        "assessment": render_values(
            record, ira_fraction=cli.decimal_fraction_payload(record.ira_fraction)),
        "eligible": decision.eligible, "decision": decision.decision.value,
        "earliest_eligible_on": cli.iso_or_none(decision.earliest_eligible_on),
        "reassess_on": cli.iso_or_none(decision.reassess_on),
        "ira": {"score": decision.ira.score, "max_score": decision.ira.max_score,
                "score_fraction": cli.decimal_fraction_payload(
                    decision.ira.score_fraction),
                "band": decision.ira.band,
                "contributing": list(decision.ira.contributing),
                "deferral_days": decision.ira.deferral_days},
        "findings": [render_values(finding) for finding in decision.findings],
    }
    lines = [f"{record.assessment_id}\t{record.donor_id}\t{decision.decision.value}"
             f"\tira {decision.ira.score}/{decision.ira.max_score} {decision.ira.band}"]
    lines += [f"{finding.code}\t{finding.kind.value}\t"
              f"{cli.iso_or_none(finding.eligible_on) or '-'}\t{finding.detail}"
              for finding in decision.findings]
    if decision.earliest_eligible_on and not decision.eligible:
        lines.append(f"earliest_eligible_on\t{decision.earliest_eligible_on}")
    elif decision.reassess_on:
        lines.append(f"reassess_on\t{decision.reassess_on}")
    cli.emit(args, payload, "\n".join(lines), out)
    return 0 if decision.eligible else 1


def _medications(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    del store  # catalogue read; no database state involved
    chosen = adv.medications_in_category(args.category)
    entries = [render_values(medication) for medication in chosen]
    lines = [f"{medication.code}\t{medication.name}\t{medication.category}\t"
             f"{medication.washout_days if medication.washout_days is not None else 'permanent'}"
             + ("\tplatelet_only" if medication.platelet_only else "")
             for medication in chosen]
    return cli.emit_listing(args, "medications", entries, lines,
                            "no medications in catalogue", out=out)


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    summary = EligibilityAdvStore(store).summary(on=cli.on_date(args))
    payload: dict[str, object] = {
        "on": summary.on.isoformat(), "assessments": summary.assessments,
        "donors_assessed": summary.donors_assessed,
        "eligible_latest": summary.eligible_latest,
        "deferred_latest": summary.deferred_latest,
        "permanent_latest": summary.permanent_latest,
        "review_latest": summary.review_latest,
        "due_reassessment": summary.due_reassessment,
        "eligible_fraction": cli.decimal_fraction_payload(summary.eligible_fraction),
        "decision_counts": dict(summary.decision_counts),
        "ira_band_counts": dict(summary.ira_band_counts),
        "category_counts": dict(summary.category_counts),
        "upcoming": [render_values(
            record, ira_fraction=cli.decimal_fraction_payload(record.ira_fraction))
            for record in summary.upcoming],
    }
    text = (f"assessments {summary.assessments}\tdonors {summary.donors_assessed}"
            f"\teligible {summary.eligible_latest}\tdeferred {summary.deferred_latest}"
            f"\tpermanent {summary.permanent_latest}\treview {summary.review_latest}"
            f"\tdue {summary.due_reassessment}")
    cli.emit(args, payload, text, out)
    return 1 if summary.deferred_latest else 0


AREA = cli.DbArea("eligibility", register, cli.area_run(
    {"assess": _assess, "medications": _medications, "summary": _summary},
    "eligibility_command"))
