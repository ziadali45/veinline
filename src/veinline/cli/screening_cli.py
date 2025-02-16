"""Donor screening commands over the deferral rules engine.

``questions`` and ``rules`` print the questionnaire and the versioned
catalogue behind it. ``evaluate`` judges answers without recording
anything; ``record`` stores the screening for a donor and derives the
deferral. Both exit 0 when eligible and 1 when deferred, with the
findings payload either way; unusable answers exit 2 through the
shared typed errors. ``history`` lists a donor's recorded screenings.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import TYPE_CHECKING, TextIO, TypeVar

from veinline.cli.common import (
    DbArea,
    Handler,
    SubParsers,
    add_notes_argument,
    add_page_arguments,
    area_run,
    emit,
    emit_listing,
    iso_or_none,
    log,
)
from veinline.deferral_rule_store import DeferralRuleStore, RecordedScreening
from veinline.deferral_rules import (
    DatedAnswer,
    IllnessKind,
    MedicationClass,
    MedicationUse,
    RiskExposure,
    RiskExposureKind,
    ScreeningAnswers,
    ScreeningOutcome,
    SurgeryKind,
    VaccinationKind,
    answers_payload,
    evaluate_screening,
)
from veinline.failures import reject
from veinline.records import render_values
from veinline.timeutil import parse_date, parse_date_or_none
from veinline.validation import ParseableEnum

if TYPE_CHECKING:
    from veinline.store import Store

EnumT = TypeVar("EnumT", bound=ParseableEnum)


def _add_answer_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on", default=None, help="screening date, YYYY-MM-DD")
    parser.add_argument("--malaria-returned-on", default=None,
                        help="return date from a malaria-risk region, YYYY-MM-DD")
    parser.add_argument("--malaria-region", default="", help="malaria-risk region visited")
    parser.add_argument("--medication", action="append", default=[],
                        help="CLASS:YYYY-MM-DD last dose, or CLASS:current; repeatable")
    parser.add_argument("--tattoo-on", default=None, help="tattoo date, YYYY-MM-DD")
    parser.add_argument("--piercing-on", default=None, help="piercing date, YYYY-MM-DD")
    parser.add_argument("--surgery", default=None,
                        help="major|minor|dental_extraction:YYYY-MM-DD")
    parser.add_argument("--pregnant", action="store_true", help="currently pregnant")
    parser.add_argument("--delivered-on", default=None, help="delivery date, YYYY-MM-DD")
    parser.add_argument("--breastfeeding", action="store_true",
                        help="currently breastfeeding")
    parser.add_argument("--breastfeeding-ended-on", default=None,
                        help="date breastfeeding ended, YYYY-MM-DD")
    parser.add_argument("--illness", default=None,
                        help="fever|gastroenteritis|respiratory_infection|"
                             "malaria_episode:YYYY-MM-DD recovered")
    parser.add_argument("--vaccination", default=None,
                        help="live|inactivated:YYYY-MM-DD")
    parser.add_argument("--risk-exposure", action="append", default=[],
                        help="KIND:YYYY-MM-DD, or KIND alone for permanent kinds; repeatable")


def register(sub: SubParsers) -> None:
    commands = sub.add_parser(
        "screening", help="donor screening questionnaire and deferral rules"
    ).add_subparsers(dest="screening_command", required=True)
    commands.add_parser("questions", help="list the screening questionnaire")
    commands.add_parser("rules", help="list the versioned deferral rule catalogue")
    evaluate = commands.add_parser("evaluate", help="judge answers without recording")
    _add_answer_arguments(evaluate)
    record = commands.add_parser("record", help="record a donor screening and derive deferral")
    record.add_argument("donor_id")
    record.add_argument("--id", required=True, help="unique screening identifier")
    _add_answer_arguments(record)
    add_notes_argument(record)
    history = commands.add_parser("history", help="list a donor's recorded screenings")
    history.add_argument("donor_id")
    add_page_arguments(history)


def _kind_and_rest(text: str, enum_type: type[EnumT], field: str) -> tuple[EnumT, str]:
    kind_text, separator, rest = text.partition(":")
    if not separator or not rest:
        reject(f"{field} answer {text!r} must be KIND:YYYY-MM-DD", f"invalid_{field}_answer")
    return enum_type.parse(kind_text), rest


def _dated(text: str | None, enum_type: type[EnumT], field: str) -> DatedAnswer | None:
    if text is None:
        return None
    kind, rest = _kind_and_rest(text, enum_type, field)
    return DatedAnswer(kind.value, parse_date(rest, field))


def _medication(text: str) -> MedicationUse:
    kind, rest = _kind_and_rest(text, MedicationClass, "medication")
    if rest == "current":
        return MedicationUse(kind, still_taking=True)
    return MedicationUse(kind, parse_date(rest, "medication"))


def _exposure(text: str) -> RiskExposure:
    kind_text, separator, rest = text.partition(":")
    kind = RiskExposureKind.parse(kind_text)
    occurred = parse_date(rest, "risk-exposure") if separator and rest else None
    if separator and not rest:
        reject(f"risk exposure {text!r} has an empty date", "invalid_risk_exposure_answer")
    return RiskExposure(kind, occurred)


def _answers(args: argparse.Namespace) -> ScreeningAnswers:
    return ScreeningAnswers(
        malaria_returned_on=parse_date_or_none(args.malaria_returned_on, "malaria-returned-on"),
        malaria_region=args.malaria_region,
        medications=tuple(_medication(text) for text in args.medication),
        tattoo_on=parse_date_or_none(args.tattoo_on, "tattoo-on"),
        piercing_on=parse_date_or_none(args.piercing_on, "piercing-on"),
        surgery=_dated(args.surgery, SurgeryKind, "surgery"),
        pregnant=args.pregnant,
        delivered_on=parse_date_or_none(args.delivered_on, "delivered-on"),
        breastfeeding=args.breastfeeding,
        breastfeeding_ended_on=parse_date_or_none(
            args.breastfeeding_ended_on, "breastfeeding-ended-on"),
        illness=_dated(args.illness, IllnessKind, "illness"),
        vaccination=_dated(args.vaccination, VaccinationKind, "vaccination"),
        risk_exposures=tuple(_exposure(text) for text in args.risk_exposure),
    )


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if args.on else date.today()


def _outcome_payload(outcome: ScreeningOutcome) -> dict[str, object]:
    return {
        "screened_on": outcome.screened_on.isoformat(), "eligible": outcome.eligible,
        "permanent": outcome.permanent,
        "earliest_eligible_on": iso_or_none(outcome.earliest_eligible_on),
        "reassess_on": iso_or_none(outcome.reassess_on),
        "catalogue_version": outcome.catalogue_version,
        "rule_codes": list(outcome.rule_codes),
        "findings": [render_values(finding) for finding in outcome.findings],
    }


def _outcome_lines(outcome: ScreeningOutcome, subject: str) -> list[str]:
    if outcome.eligible:
        return [f"{subject} is eligible to donate on {outcome.screened_on}"]
    verdict = "permanently deferred" if outcome.permanent else "deferred"
    lines = [f"{subject} is {verdict} on {outcome.screened_on}"]
    for finding in outcome.findings:
        until = iso_or_none(finding.eligible_on) or (
            "permanent" if finding.kind.value == "permanent" else "open-ended")
        lines.append(f"{finding.rule_code}\t{finding.kind.value}\t{until}\t{finding.detail}")
    if outcome.earliest_eligible_on is not None:
        lines.append(f"earliest eligible {outcome.earliest_eligible_on}")
    elif outcome.reassess_on is not None:
        lines.append(f"reassess on {outcome.reassess_on}")
    return lines


def _questions(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    questions = DeferralRuleStore(store).questions()
    entries = [render_values(question) for question in questions]
    lines = [f"{q.question_id}\t{q.prompt}\t({q.answer_hint})" for q in questions]
    emit_listing(args, "questions", entries, lines, "no questions", out=out)
    return 0


def _rules(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    version, rules = DeferralRuleStore(store).rules_catalogue()
    entries = [render_values(rule) for rule in rules]
    lines = [f"{rule.code}\t{rule.kind.value}\t"
             f"{rule.duration_days if rule.duration_days is not None else '-'}\t{rule.summary}"
             for rule in rules]
    payload: dict[str, object] = {"catalogue_version": version, "rules": entries,
                                  "count": len(entries)}
    emit(args, payload, "\n".join([f"catalogue {version}", *lines]), out)
    return 0


def _evaluate(args: argparse.Namespace, _store: Store, out: TextIO) -> int:
    outcome = evaluate_screening(_answers(args), on=_on(args))
    emit(args, _outcome_payload(outcome), "\n".join(_outcome_lines(outcome, "donor")), out)
    return 0 if outcome.eligible else 1


def _recorded_payload(recorded: RecordedScreening) -> dict[str, object]:
    return {
        "screening_id": recorded.screening_id, "donor_id": recorded.donor_id,
        "actor": recorded.actor, "notes": recorded.notes,
        "deferral_id": recorded.deferral_id, "answers": answers_payload(recorded.answers),
        **_outcome_payload(recorded.outcome),
    }


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    recorded = DeferralRuleStore(store).record_screening(
        args.id, args.donor_id, _on(args), _answers(args), actor=args.actor, notes=args.notes)
    log.info("screening.recorded", screening_id=recorded.screening_id,
             donor_id=recorded.donor_id, eligible=recorded.outcome.eligible, actor=args.actor)
    lines = _outcome_lines(recorded.outcome, recorded.donor_id)
    if recorded.deferral_id is not None:
        lines.append(f"deferral {recorded.deferral_id}")
    emit(args, {"screening": _recorded_payload(recorded)}, "\n".join(lines), out)
    return 0 if recorded.outcome.eligible else 1


def _history(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    records = DeferralRuleStore(store).screening_history(
        args.donor_id, limit=args.limit, offset=args.offset)
    entries = [_recorded_payload(recorded) for recorded in records]
    lines = []
    for recorded in records:
        verdict = "eligible" if recorded.outcome.eligible else ",".join(
            recorded.outcome.rule_codes)
        lines.append(f"{recorded.screening_id}\t{recorded.screened_on}\t{verdict}"
                     f"\tdeferral {recorded.deferral_id or '-'}")
    payload: dict[str, object] = {"donor_id": args.donor_id, "screenings": entries,
                                  "count": len(entries)}
    emit(args, payload, "\n".join(lines) or "no screenings recorded", out)
    return 0


_HANDLERS: dict[str, Handler] = {
    "questions": _questions, "rules": _rules, "evaluate": _evaluate,
    "record": _record, "history": _history,
}

run = area_run(_HANDLERS, "screening_command")
AREA = DbArea("screening", register, run)
