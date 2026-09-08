"""Haemoglobin commands: record, screen, summary.

Exit 1 carries the payload whenever a variant is present, the
donor is ineligible, or screening needs action; unusable input
exits 2. ``summary`` with a donor reports that donor; without
one, panel prevalence and the sickle-negative unit listing."""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import TextIO

from veinline import haemoglobin as hb
from veinline.cli import common as cli
from veinline.failures import reject
from veinline.haemoglobin_store import DonorVariantSummary, HaemoglobinStore
from veinline.records import render_values
from veinline.store import Store
from veinline.timeutil import parse_date_or_none, utc_now

_INDEX_FLAGS = (("--mcv", "MCV in fL, exact e.g. 72.5"), ("--mch", "MCH in pg"),
                ("--mchc", "MCHC in g/dL"), ("--rbc", "RBC x10^12/L"),
                ("--haemoglobin", "haemoglobin in g/dL"),
                ("--haematocrit", "haematocrit in percent"))


def _add_indices(parser: argparse.ArgumentParser) -> None:
    for flag, help_text in _INDEX_FLAGS:
        parser.add_argument(flag, default=None, help=help_text)


def _exact(text: str | None, field: str,
           band: tuple[Fraction, Fraction]) -> Fraction | None:
    return hb.parse_exact(text, field, band) if text is not None else None


def _indices(args: argparse.Namespace) -> hb.RedCellIndices:
    """Measured indices, or derived from Hb/haematocrit/RBC."""
    rbc = _exact(args.rbc, "rbc", hb.RBC_BAND)
    level = _exact(args.haemoglobin, "haemoglobin", hb.HB_BAND_G_DL)
    if rbc is None or level is None:
        reject("--rbc and --haemoglobin are required", "missing_indices")
    mcv = _exact(args.mcv, "mcv", hb.MCV_BAND_FL)
    mch = _exact(args.mch, "mch", hb.MCH_BAND_PG)
    mchc = _exact(args.mchc, "mchc", hb.MCHC_BAND_G_DL)
    hct = _exact(args.haematocrit, "haematocrit", hb.HCT_BAND_PCT)
    if mcv is not None and mch is not None and mchc is not None and hct is not None:
        return hb.validate_indices(hb.RedCellIndices(mcv, mch, mchc, rbc, level, hct))
    if hct is not None and mcv is None and mch is None and mchc is None:
        return hb.derive_indices(haemoglobin_g_dl=level, haematocrit_pct=hct,
                                 rbc_10e12_l=rbc)
    return reject("give --mcv/--mch/--mchc/--haematocrit, or --haematocrit "
                  "alone to derive", "incomplete_indices")


def _hplc(args: argparse.Namespace) -> hb.HplcFractions | None:
    peaks = {name: _exact(getattr(args, name), name, hb.FRACTION_BAND_PCT)
             for name in ("hba", "hba2", "hbf", "hbs", "hbc", "hbe", "hbd")}
    if all(value is None for value in peaks.values()):
        return None
    if peaks["hba"] is None or peaks["hba2"] is None or peaks["hbf"] is None:
        reject("HPLC needs --hba, --hba2, and --hbf beside any variant peak",
               "incomplete_hplc")
    return hb.validate_hplc(hb.HplcFractions(
        peaks["hba"], peaks["hba2"], peaks["hbf"],
        peaks["hbs"] or Fraction(0), peaks["hbc"] or Fraction(0),
        peaks["hbe"] or Fraction(0), peaks["hbd"] or Fraction(0)))


def _record_payload(record: hb.VariantRecord) -> dict[str, object]:
    payload = render_values(record)
    indices = payload["indices"]
    if not isinstance(indices, dict):
        reject("variant record indices did not render as a mapping", "indices_invalid")
    for field in ("mcv_fl", "mch_pg", "mchc_g_dl", "rbc_10e12_l",
                  "haemoglobin_g_dl", "haematocrit_pct"):
        indices[field] = cli.fraction_payload(getattr(record.indices, field),
                                              decimal=True)
    for field in ("hba2_pct", "hbf_pct", "variant_pct"):
        payload[field] = cli.fraction_payload(getattr(record, field), decimal=True)
    payload["variant_label"] = record.variant.label
    payload["mentzer_index"] = cli.fraction_payload(record.mentzer_index, decimal=True)
    payload["mentzer_reading"] = hb.mentzer_reading(record.indices).value
    return payload


def _eligible(summary: DonorVariantSummary) -> bool:
    return bool(summary.eligibility and summary.eligibility.eligible)


def _label_payload(label: hb.LabelDecision) -> dict[str, object]:
    return render_values(label)



def _summary_payload(summary: DonorVariantSummary) -> dict[str, object]:
    return {
        "donor_id": summary.donor_id, "sex": summary.sex.value,
        "variant": summary.variant.value if summary.variant else None,
        "variant_label": summary.variant.label if summary.variant else None,
        "latest": _record_payload(summary.latest) if summary.latest else None,
        "eligibility": (render_values(summary.eligibility)
                        if summary.eligibility else None),
        "labels": {"general": _label_payload(summary.general_label),
                   "neonatal": _label_payload(summary.neonatal_label),
                   "exchange": _label_payload(summary.exchange_label)},
        "record_count": summary.record_count,
        "screening_count": summary.screening_count,
        "latest_screening": (render_values(summary.latest_screening)
                             if summary.latest_screening else None),
        "action_needed": summary.action_needed,
    }



def _add_id_donor(parser: argparse.ArgumentParser, noun: str) -> None:
    parser.add_argument("--id", required=True, help=f"unique {noun} identifier")
    parser.add_argument("--donor", required=True, help="registered donor identifier")


def register(sub: cli.SubParsers) -> None:
    commands = cli.command_group(sub, "haemoglobin",
                                 "haemoglobin variants and thalassaemia screening")
    record = commands.add_parser("record", help="record a confirmed variant pattern")
    _add_id_donor(record, "record")
    record.add_argument("--variant", required=True,
                        help="aa, as, ss, ac, cc, sc, ae, ee, ad, beta_thal_trait, "
                             "beta_thal_major, beta_thal_intermedia, s_beta_thal, "
                             "alpha_thal_trait, or hbh")
    record.add_argument("--tested-on", default=None, help="test date, YYYY-MM-DD")
    record.add_argument("--method", default="hplc",
                        help="hplc, second_sample_hplc, globin_genotype, "
                             "or isoelectric_focusing")
    _add_indices(record)
    record.add_argument("--hba2", default=None, help="HbA2 percent, exact")
    record.add_argument("--hbf", default=None, help="HbF percent, exact")
    record.add_argument("--variant-pct", default=None, help="variant peak percent")
    cli.add_notes_argument(record)
    screen = commands.add_parser("screen", help="run and record donor screening")
    _add_id_donor(screen, "screening")
    screen.add_argument("--screened-on", default=None, help="screening date, YYYY-MM-DD")
    screen.add_argument("--ferritin", default=None, help="ferritin ng/mL, exact")
    screen.add_argument("--fresh", action="store_true",
                        help="ignore any confirmed pattern and screen from indices")
    _add_indices(screen)
    for name in ("hba", "hba2", "hbf", "hbs", "hbc", "hbe", "hbd"):
        screen.add_argument(f"--{name}", default=None, help=f"{name.upper()} percent")
    cli.add_notes_argument(screen)
    summary = commands.add_parser("summary", help="donor summary, or panel prevalence")
    summary.add_argument("donor_id", nargs="?", default=None)
    cli.add_page_arguments(summary)


def _record(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    tested_on = parse_date_or_none(args.tested_on, "tested-on") or utc_now().date()
    fractions = {name: _exact(getattr(args, name), name, hb.FRACTION_BAND_PCT)
                 for name in ("hba2", "hbf")}
    peak = _exact(args.variant_pct, "variant", hb.FRACTION_BAND_PCT)
    if fractions["hba2"] is None or fractions["hbf"] is None or peak is None:
        reject("--hba2, --hbf, and --variant-pct are required", "missing_fractions")
    record = hb.VariantRecord(
        args.id, args.donor, hb.HbVariant.parse(args.variant), tested_on,
        hb.ConfirmationMethod.parse(args.method), _indices(args),
        fractions["hba2"], fractions["hbf"], peak, recorded_by=args.actor,
        notes=args.notes)
    stored = HaemoglobinStore(store).record_variant(record, actor=args.actor)
    summary = HaemoglobinStore(store).summary(stored.donor_id)
    payload: dict[str, object] = {"record": _record_payload(stored),
               "eligibility": render_values(summary.eligibility)
               if summary.eligibility else None,
               "labels": {"general": render_values(summary.general_label),
                          "neonatal": render_values(summary.neonatal_label),
                          "exchange": render_values(summary.exchange_label)}}
    eligible = _eligible(summary)
    text = (f"{stored.record_id}\t{stored.donor_id}\t{stored.variant.label}"
            f"\tMentzer {stored.mentzer_index}"
            f"\t{'eligible' if eligible else 'ineligible'}"
            f"\t{summary.neonatal_label.label_text}")
    cli.emit(args, payload, text, out)
    variant_present = stored.variant is not hb.HbVariant.AA
    return 1 if variant_present or summary.action_needed else 0


def _screen(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    screened_on = parse_date_or_none(args.screened_on, "screened-on") or utc_now().date()
    ferritin = _exact(args.ferritin, "ferritin", (Fraction(0), Fraction(2000)))
    stored = HaemoglobinStore(store).screen_donor(
        args.id, args.donor, _indices(args), actor=args.actor,
        screened_on=screened_on, ferritin_ng_ml=ferritin, hplc=_hplc(args),
        use_confirmed=not args.fresh, notes=args.notes)
    payload = render_values(stored)
    payload["mentzer_index"] = cli.fraction_payload(stored.mentzer_index, decimal=True)
    payload["action_needed"] = stored.action_needed
    suggested = stored.suggested_variant.label if stored.suggested_variant else "-"
    text = (f"{stored.screening_id}\t{stored.donor_id}\t{stored.step.value}"
            f"\tMentzer {stored.mentzer_index} ({stored.mentzer_reading.value})"
            f"\tsuggested {suggested}"
            f"\tnext {','.join(stored.next_tests) or 'none'}")
    cli.emit(args, {"screening": payload}, text, out)
    return 1 if stored.action_needed else 0



def _summary(args: argparse.Namespace, store: Store, out: TextIO) -> int:
    haemoglobin = HaemoglobinStore(store)
    if args.donor_id:
        summary = haemoglobin.summary(args.donor_id)
        if summary.latest is None:
            text = f"{summary.donor_id}\tno haemoglobin variant record"
        else:
            eligible = _eligible(summary)
            text = (f"{summary.donor_id}\t{summary.latest.variant.label}"
                    f"\t{'eligible' if eligible else 'ineligible'}"
                    f"\t{summary.neonatal_label.label_text}")
        cli.emit(args, _summary_payload(summary), text, out)
        return 1 if summary.action_needed or summary.latest is None else 0
    return _panel_summary(args, haemoglobin, out)


def _panel_summary(args: argparse.Namespace, haemoglobin: HaemoglobinStore,
                   out: TextIO) -> int:
    prevalence = haemoglobin.prevalence_summary()
    units = haemoglobin.sickle_negative_units(**cli.page_kwargs(args))
    rates = []
    for rate in prevalence.rates:
        entry = render_values(rate)
        entry["rate"] = cli.fraction_payload(rate.rate, decimal=True)
        entry["percent"] = cli.fraction_payload(rate.percent, decimal=True)
        entry["per_1000"] = cli.fraction_payload(rate.per_1000, decimal=True)
        entry["one_in"] = cli.fraction_payload(rate.one_in, decimal=True)
        rates.append(entry)
    payload: dict[str, object] = {
        "screened_donors": prevalence.screened_donors,
        "recorded_donors": prevalence.recorded_donors,
        "carrier_rate": cli.fraction_payload(prevalence.carrier_rate, decimal=True),
        "prevalence": rates,
        "sickle_negative_units": [render_values(unit) for unit in units],
        "sickle_negative_count": len(units),
    }
    lines = [f"screened {prevalence.screened_donors}\trecorded "
             f"{prevalence.recorded_donors}\tcarrier rate "
             f"{prevalence.carrier_rate if prevalence.carrier_rate is not None else '-'}"]
    lines += [f"{rate.variant.label}\t{rate.donors}/{rate.screened}"
              f"\t{rate.percent}%" for rate in prevalence.rates if rate.donors]
    lines += [f"{unit.unit_id}\t{unit.blood_group}\t{unit.label_text}"
              for unit in units]
    cli.emit(args, payload, "\n".join(lines), out)
    variant_present = any(rate.donors and rate.variant is not hb.HbVariant.AA
                          for rate in prevalence.rates)
    return 1 if variant_present else 0



AREA = cli.DbArea("haemoglobin", register, cli.area_run(
    {"record": _record, "screen": _screen, "summary": _summary},
    "haemoglobin_command"))
