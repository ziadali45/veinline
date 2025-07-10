"""HLA platelet commands: type, antibody, cci, match.

``type`` records a patient's or a donor's HLA-A/B typing;
``antibody`` records one anti-HLA panel with its exact PRA; ``cci``
records one transfusion increment and answers with the
refractoriness assessment, exiting 1 with the full payload when the
patient is refractory; ``match`` ranks typed donors for the patient
-- antigen-negative and crossmatch-compatible first by grade --
exiting 1 with the payload when no donor is selectable, including
when the patient is not typed yet. Unusable input exits 2 as
everywhere else. PRA and CCI travel as exact fractions beside a
rounded decimal.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import hla_platelets as hla
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.hla_platelets_store import HlaPlateletStore, PatientHlaSummary, RankedDonors
from veinline.lab_qc import parse_qc_decimal
from veinline.records import render_values
from veinline.store import Store
from veinline.validation import validate_page


def _fraction(value: Fraction | None) -> dict[str, object] | None:
    return cli.fraction_payload(value, decimal=True)


def _typing_payload(record: hla.PatientHlaTyping | hla.DonorHlaTyping | None
                    ) -> dict[str, object] | None:
    if record is None:
        return None
    return render_values(record, antigens=list(record.typing.antigens))


def _panel_payload(panel: hla.AntibodyPanel | None) -> dict[str, object] | None:
    if panel is None:
        return None
    return render_values(panel, pra_percent=_fraction(panel.pra_percent),
                         sensitisation=panel.sensitisation.value)


def _assessment_payload(assessment: hla.RefractorinessAssessment) -> dict[str, object]:
    return render_values(assessment, latest_cci=_fraction(assessment.latest_cci),
                         refractory=assessment.refractory)


def _summary_payload(summary: PatientHlaSummary) -> dict[str, object]:
    return {"patient_ref": summary.patient_ref, "typing": _typing_payload(summary.typing),
            "latest_panel": _panel_payload(summary.latest_panel),
            "antibody_panels": summary.antibody_panels,
            "specificities": list(summary.specificities),
            "assessment": _assessment_payload(summary.assessment)}


def _summary_line(summary: PatientHlaSummary) -> str:
    typing = summary.typing.typing.describe() if summary.typing else "not typed"
    panel = summary.latest_panel
    pra = f"PRA {panel.pra_percent}% {panel.sensitisation.value}" if panel else "no panel"
    assessment = summary.assessment
    return (f"{summary.patient_ref}\t{typing}\t{pra}"
            f"\tspecificities {','.join(summary.specificities) or 'none'}"
            f"\t{assessment.status.value} ({assessment.episodes} CCI episodes)")


def _match_payload(match: hla.DonorMatch) -> dict[str, object]:
    return render_values(match, mismatch_count=match.mismatch_count,
                         antigen_negative=match.antigen_negative,
                         selectable=match.selectable, reason_codes=list(match.reason_codes))


def _match_line(match: hla.DonorMatch) -> str:
    mismatched = ",".join(match.mismatched_antigens) or "none"
    return (f"{match.donor_id}\tgrade {match.grade.value}\tmismatched {mismatched}"
            f"\tcrossmatch {match.crossmatch.value}"
            + (f"\t{', '.join(match.reason_codes)}" if match.reason_codes else ""))


def register(sub: cli.SubParsers) -> None:
    parser = sub.add_parser("hla", help="HLA-matched platelet support")
    commands = parser.add_subparsers(dest="hla_command", required=True)
    typing = commands.add_parser("type", help="record patient or donor HLA-A/B typing")
    typing.add_argument("--patient", default=None, help="patient reference to type")
    typing.add_argument("--donor", default=None, help="registered donor to type")
    typing.add_argument("--a", required=True, help="HLA-A allele pair, e.g. 02:01,03:01")
    typing.add_argument("--b", required=True, help="HLA-B allele pair, e.g. 07:02,44:02")
    cli.add_mutation_arguments(typing)
    antibody = commands.add_parser("antibody", help="record an anti-HLA antibody panel")
    antibody.add_argument("patient_ref")
    antibody.add_argument("--id", required=True, help="unique panel identifier")
    antibody.add_argument("--specificities", default="",
                          help="antibody targets, e.g. A11,B35; empty when none found")
    antibody.add_argument("--reactive", type=int, required=True, help="reactive panel cells")
    antibody.add_argument("--panel-total", type=int, required=True, help="panel cells tested")
    cli.add_mutation_arguments(antibody)
    cci = commands.add_parser("cci", help="record a CCI episode; exit 1 when refractory")
    cci.add_argument("patient_ref")
    cci.add_argument("--id", required=True, help="unique episode identifier")
    cci.add_argument("--timing", required=True, help="one_hour or twenty_four_hour")
    cci.add_argument("--pre", required=True, help="pre-transfusion count, x10^9/L")
    cci.add_argument("--post", required=True, help="post-transfusion count, x10^9/L")
    cci.add_argument("--bsa", required=True, help="body-surface area, m2")
    cci.add_argument("--dose", required=True, help="platelets transfused, x10^11")
    cli.add_mutation_arguments(cci)
    match = commands.add_parser("match", help="rank typed donors; exit 1 when none selectable")
    match.add_argument("patient_ref")
    match.add_argument("--crossmatch-compatible", default="",
                       help="comma-separated donor ids crossmatch-compatible")
    match.add_argument("--crossmatch-incompatible", default="",
                       help="comma-separated donor ids crossmatch-incompatible")
    match.add_argument("--limit", type=int, default=20, help="ranked donors to show")


def _exact(text: str, field: str) -> Fraction:
    return Fraction(parse_qc_decimal(text, field))


def _type(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    if bool(args.patient) == bool(args.donor):
        reject("type needs exactly one of --patient or --donor", "hla_typing_subject")
    typing = hla.parse_platelet_typing(args.a, args.b)
    hla_store = HlaPlateletStore(store)
    at = cli.at_moment(args)
    fields = (typing.a[0], typing.a[1], typing.b[0], typing.b[1], at)
    if args.patient:
        record: hla.PatientHlaTyping | hla.DonorHlaTyping = hla_store.record_patient_typing(
            hla.PatientHlaTyping(args.patient, *fields, args.notes), actor=args.actor)
        subject = args.patient
    else:
        record = hla_store.record_donor_typing(
            hla.DonorHlaTyping(args.donor, *fields, args.notes), actor=args.actor)
        subject = args.donor
    cli.emit(args, {"typing": _typing_payload(record)},
             f"{subject}\t{typing.describe()}\tantigens {','.join(typing.antigens)}", out)
    return 0


def _antibody(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    panel = HlaPlateletStore(store).record_antibody_panel(hla.AntibodyPanel(
        args.id, args.patient_ref, hla.parse_specificities(args.specificities),
        args.reactive, args.panel_total, cli.at_moment(args), args.notes), actor=args.actor)
    cli.emit(args, {"panel": _panel_payload(panel)},
             f"{panel.patient_ref}\tPRA {panel.pra_percent}%"
             f" ({panel.panel_reactive}/{panel.panel_total})"
             f"\t{panel.sensitisation.value}"
             f"\tspecificities {','.join(panel.specificities) or 'none'}", out)
    return 0


def _cci(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    hla_store = HlaPlateletStore(store)
    episode = hla_store.record_cci_episode(hla.CciEpisode(
        args.id, args.patient_ref, cli.at_moment(args), hla.CciTiming.parse(args.timing),
        _exact(args.pre, "pre_count"), _exact(args.post, "post_count"),
        _exact(args.bsa, "bsa_m2"), _exact(args.dose, "dose_e11"), args.notes),
        actor=args.actor)
    summary = hla_store.patient_summary(args.patient_ref)
    episode_payload = render_values(episode, increment=_fraction(episode.increment),
                                    cci=_fraction(episode.cci), poor=episode.poor)
    payload: dict[str, object] = {"episode": episode_payload,
                                  "summary": _summary_payload(summary)}
    text = (f"{episode.patient_ref}\t{episode.timing.value} CCI {episode.cci}"
            f"\t{'poor' if episode.poor else 'adequate'}"
            f"\t{summary.assessment.status.value}")
    cli.emit(args, payload, text, out)
    return 1 if summary.assessment.refractory else 0


def _crossmatch_results(args: argparse.Namespace) -> dict[str, hla.CrossmatchResult]:
    results: dict[str, hla.CrossmatchResult] = {}
    for text, result in ((args.crossmatch_compatible, hla.CrossmatchResult.COMPATIBLE),
                         (args.crossmatch_incompatible, hla.CrossmatchResult.INCOMPATIBLE)):
        for donor_id in (part.strip() for part in text.split(",") if part.strip()):
            if donor_id in results:
                reject(f"donor {donor_id} has two crossmatch results",
                       "conflicting_crossmatch_result")
            results[donor_id] = result
    return results


def _match(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    validate_page(args.limit, 0)
    ranked: RankedDonors = HlaPlateletStore(store).ranked_donors(
        args.patient_ref, crossmatch=_crossmatch_results(args))
    selection = ranked.selection
    shown = selection.ranked[:args.limit] if selection else ()
    payload: dict[str, object] = {"summary": _summary_payload(ranked.summary),
               "ranked": [_match_payload(match) for match in shown],
               "excluded": [_match_payload(match) for match in selection.excluded]
               if selection else [],
               "count": len(selection.ranked) if selection else 0,
               "reason_codes": list(ranked.reason_codes)}
    lines = [_summary_line(ranked.summary), *(_match_line(match) for match in shown)]
    if selection and selection.excluded:
        lines.append("excluded:")
        lines.extend(_match_line(match) for match in selection.excluded)
    if ranked.reason_codes:
        lines.append(f"no selectable donor: {', '.join(ranked.reason_codes)}")
    cli.emit(args, payload, "\n".join(lines), out)
    return 0 if selection is not None and selection.has_match else 1


AREA = cli.DbArea("hla", register, cli.area_run(
    {"type": _type, "antibody": _antibody, "cci": _cci, "match": _match}, "hla_command"))
