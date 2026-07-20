"""Iron programme commands: enrol, dispense, summary.

Exit 1 carries the payload whenever a summary (or a dispensing
visit) finds the donor non-adherent — under 80% of due doses taken
once at least seven are due — so scripts can branch on the code and
still read the exact adherence behind it. Unusable input exits 2.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import ferritin as fe
from veinline import iron_program as ip
from veinline.cli import common as cli
from veinline.iron_program_store import EnrolmentSummary, IronProgramStore, ProgrammeSummary
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.decimal_fraction_payload(value)


def _enrolment_payload(enrolment: ip.ProgrammeEnrolment) -> dict[str, object]:
    payload = render_values(enrolment)
    payload["baseline_ferritin_ng_ml"] = _fraction(enrolment.baseline_ferritin_ng_ml)
    payload["ends_on"] = enrolment.ends_on.isoformat()
    payload["scheduled_tablets"] = enrolment.scheduled_tablets
    payload["planned_cost_minor"] = enrolment.planned_cost_minor
    payload["dispensing_schedule"] = [render_values(slot)
                                      for slot in ip.dispensing_schedule(enrolment)]
    return payload


def _adherence_payload(adherence: ip.Adherence) -> dict[str, object]:
    payload = render_values(adherence)
    payload["fraction"] = _fraction(adherence.fraction)
    payload["percent"] = _fraction(adherence.percent)
    payload["tablets_on_hand"] = adherence.tablets_on_hand
    payload["adherent"] = adherence.adherent
    return payload


def _response_payload(response: ip.ResponseEvaluation | None) -> dict[str, object] | None:
    if response is None:
        return None
    payload = render_values(response)
    for field in ("baseline_ng_ml", "followup_ng_ml", "delta_ng_ml", "delta_per_30_days"):
        payload[field] = _fraction(getattr(response, field))
    payload["is_response"] = response.response.is_response
    return payload


def _effectiveness_payload(effect: ip.ProgrammeEffectiveness) -> dict[str, object]:
    return {
        "baseline": render_values(effect.baseline),
        "followup": render_values(effect.followup),
        "baseline_rate": _fraction(effect.baseline_rate),
        "followup_rate": _fraction(effect.followup_rate),
        "absolute_reduction": _fraction(effect.absolute_reduction),
        "relative_reduction": _fraction(effect.relative_reduction),
        "deferrals_avoided": _fraction(effect.deferrals_avoided),
    }


def _summary_payload(summary: EnrolmentSummary) -> dict[str, object]:
    return {
        "enrolment": _enrolment_payload(summary.enrolment),
        "as_of": summary.as_of.isoformat(),
        "adherence": _adherence_payload(summary.adherence),
        "non_adherent": summary.non_adherent,
        "next_dispense": (render_values(summary.next_dispense)
                          if summary.next_dispense else None),
        "followup_result_id": summary.followup_result_id,
        "response": _response_payload(summary.response),
        "cost_incurred_minor": summary.cost_incurred_minor,
        "effectiveness": _effectiveness_payload(summary.effectiveness),
    }


def _summary_line(summary: EnrolmentSummary) -> str:
    enrolment, adherence = summary.enrolment, summary.adherence
    percent = adherence.percent
    shown = f"{percent}%" if percent is not None else "insufficient data"
    line = (f"{enrolment.enrolment_id}\t{enrolment.donor_id}\t{adherence.state.value}"
            f"\tadherence {shown} ({adherence.tablets_taken}/{adherence.expected_due} due)"
            f"\tcost {summary.cost_incurred_minor} minor")
    if summary.response is not None:
        line += f"\tresponse {summary.response.response.value}"
    if summary.next_dispense is not None:
        line += (f"\tnext pack {summary.next_dispense.tablets} tablets"
                 f" due {summary.next_dispense.due_on.isoformat()}")
    return line


def _programme_payload(programme: ProgrammeSummary) -> dict[str, object]:
    return {
        "as_of": programme.as_of.isoformat(),
        "enrolment_count": programme.enrolment_count,
        "non_adherent_ids": list(programme.non_adherent_ids),
        "total_cost_minor": programme.total_cost_minor,
        "cost_per_donor_minor": _fraction(programme.cost_per_donor_minor),
        "evaluated_count": programme.evaluated_count,
        "responder_count": programme.responder_count,
        "cost_per_responder_minor": _fraction(programme.cost_per_responder_minor),
        "effectiveness": _effectiveness_payload(programme.effectiveness),
        "cost_per_deferral_avoided_minor": _fraction(
            programme.cost_per_deferral_avoided_minor),
        "enrolments": [_summary_payload(item) for item in programme.summaries],
    }


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "iron-program", "donor iron programme management")
    enrol = commands.add_parser("enrol", help="enrol an eligible donor on iron tablets")
    enrol.add_argument("--id", required=True, help="unique enrolment identifier")
    enrol.add_argument("--donor", required=True, help="registered donor identifier")
    enrol.add_argument("--ferritin", required=True,
                       help="baseline ferritin in ng/mL, exact, e.g. 12.5")
    enrol.add_argument("--donations-last-year", type=int, default=0,
                       help="red-cell donations in the last year (criteria input)")
    enrol.add_argument("--enrolled-on", default=None, help="enrolment date, YYYY-MM-DD")
    enrol.add_argument("--preparation", default=None,
                       help="ferrous_sulfate, ferrous_fumarate, or ferrous_gluconate"
                            " (default: standing plan for the baseline status)")
    enrol.add_argument("--elemental-iron-mg", type=int, default=None)
    enrol.add_argument("--doses-per-week", type=int, default=None)
    enrol.add_argument("--duration-days", type=int, default=None)
    enrol.add_argument("--tablet-cost-minor", type=int, required=True,
                       help="exact cost of one tablet in minor units")
    enrol.add_argument("--programme-cost-minor", type=int, required=True,
                       help="fixed per-donor programme cost in minor units")
    cli.add_notes_argument(enrol)
    dispense = commands.add_parser("dispense", help="dispense one pack of iron tablets")
    dispense.add_argument("--id", required=True, help="unique dispensing identifier")
    dispense.add_argument("--enrolment", required=True, help="enrolment identifier")
    dispense.add_argument("--tablets", type=int, required=True, help="tablets in this pack")
    dispense.add_argument("--taken", type=int, default=0,
                          help="doses taken since the previous visit")
    dispense.add_argument("--dispensed-on", default=None, help="dispensing date, YYYY-MM-DD")
    cli.add_notes_argument(dispense)
    summary = commands.add_parser("summary", help="course or programme summary")
    summary.add_argument("enrolment_id", nargs="?", default=None,
                         help="one enrolment; omit for the whole programme")
    summary.add_argument("--on", default=None, help="as-of date, YYYY-MM-DD")


def _enrol(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    donor = store.get_donor(args.donor.strip())
    baseline = fe.parse_ferritin(args.ferritin)
    decision = ip.assess_enrolment(baseline, donor.sex,
                                   donations_last_year=args.donations_last_year)
    plan = decision.plan
    preparation = (fe.SupplementPreparation.parse(args.preparation) if args.preparation
                   else plan.preparation)
    enrolment = ip.ProgrammeEnrolment(
        args.id, donor.donor_id,
        parse_date_or_none(args.enrolled_on, "enrolled-on") or utc_now().date(),
        baseline, decision.status, preparation,
        args.elemental_iron_mg if args.elemental_iron_mg is not None
        else plan.elemental_iron_mg or 65,
        args.doses_per_week if args.doses_per_week is not None else plan.doses_per_week or 3,
        args.duration_days if args.duration_days is not None else plan.duration_days or 60,
        args.tablet_cost_minor, args.programme_cost_minor, args.actor, notes=args.notes)
    stored = IronProgramStore(store).enrol(
        enrolment, donations_last_year=args.donations_last_year, actor=args.actor)
    payload: dict[str, object] = {"enrolment": _enrolment_payload(stored), "eligible": True,
               "reason_codes": list(decision.reason_codes)}
    text = (f"{stored.enrolment_id}\t{stored.donor_id}\t{stored.baseline_status.value}"
            f"\t{stored.scheduled_tablets} tablets over {stored.duration_days}d"
            f"\tplanned cost {stored.planned_cost_minor} minor")
    return cli.emit(args, payload, text, out)


def _dispense(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    dispensed_on = parse_date_or_none(args.dispensed_on, "dispensed-on") or utc_now().date()
    program = IronProgramStore(store)
    stored = program.dispense(
        ip.Dispensing(args.id, args.enrolment, dispensed_on, args.tablets, args.taken,
                      args.actor, notes=args.notes), actor=args.actor)
    summary = program.summary(stored.enrolment_id, on=dispensed_on)
    payload: dict[str, object] = {"dispensing": render_values(stored),
                                  "summary": _summary_payload(summary)}
    return cli.emit_verdict(args, payload, _summary_line(summary), out,
                            ok=not (summary.non_adherent))


def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    program = IronProgramStore(store)
    if args.enrolment_id:
        summary = program.summary(args.enrolment_id, on=cli.on_date(args))
        cli.emit(args, _summary_payload(summary), _summary_line(summary), out)
        return 1 if summary.non_adherent else 0
    programme = program.programme_summary(on=cli.on_date(args))
    lines = [_summary_line(item) for item in programme.summaries]
    header = (f"iron programme\t{programme.enrolment_count} enrolments"
              f"\t{len(programme.non_adherent_ids)} non-adherent"
              f"\ttotal cost {programme.total_cost_minor} minor")
    cli.emit(args, _programme_payload(programme), "\n".join([header, *lines]), out)
    return 1 if programme.non_adherent_ids else 0


AREA = cli.DbArea("iron-program", register, cli.area_run(
    {"enrol": _enrol, "dispense": _dispense, "summary": _summary},
    "iron-program_command"))
