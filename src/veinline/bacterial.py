"""Platelet bacterial screening: culture, disposition, shelf life.

Platelets are stored at room temperature, so a bacterial contaminant
introduced at collection can multiply in the bag. Screening samples
the unit or pool no earlier than 24 hours after collection -- earlier
sampling misses organisms still in lag phase -- and inoculates
aerobic (and, for large-volume delayed sampling, anaerobic) culture
bottles incubated at 35-37 C. A unit may be released
negative-to-date after 24 hours of incubation with no signal, while
the bottles keep incubating; a positive signal quarantines the unit
and every sibling from the same donation until Gram stain, organism
identification and a confirmatory repeat classify it. Only a
large-volume, both-bottle, negative-to-date screen earns the
shelf-life extension from five days to seven.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, cleaned_record, require_identifier, require_int_range

MIN_SAMPLE_DELAY_HOURS = 24
NEGATIVE_TO_DATE_HOURS = 24
FINAL_INCUBATION_HOURS = 120
BASE_SHELF_DAYS = 5
EXTENDED_SHELF_DAYS = 7
EXTENSION_MIN_TOTAL_ML = 16
EXTENSION_MIN_BOTTLE_ML = 8
EXTENSION_LATEST_INOCULATION_HOURS = 48


class UnitKind(ParseableEnum):
    APHERESIS = "apheresis"
    POOL = "pool"
    WHOLE_BLOOD_DERIVED = "whole_blood_derived"


class SampleStatus(ParseableEnum):
    INCUBATING = "incubating"
    NEGATIVE_TO_DATE = "negative_to_date"
    POSITIVE = "positive"
    CONFIRMED_POSITIVE = "confirmed_positive"
    FALSE_POSITIVE = "false_positive"
    FINAL_NEGATIVE = "final_negative"

    @property
    def needs_attention(self) -> bool:
        return self in {SampleStatus.POSITIVE, SampleStatus.CONFIRMED_POSITIVE}


class Classification(ParseableEnum):
    PENDING = "pending"
    TRUE_POSITIVE = "true_positive"
    FALSE_POSITIVE = "false_positive"
    INDETERMINATE = "indeterminate"
    NOT_APPLICABLE = "not_applicable"


class Bottle(ParseableEnum):
    AEROBIC = "aerobic"
    ANAEROBIC = "anaerobic"
    BOTH = "both"
    NONE = "none"

    @property
    def count(self) -> int:
        return 2 if self is Bottle.BOTH else 0 if self is Bottle.NONE else 1


class EventKind(ParseableEnum):
    NEGATIVE_TO_DATE = "negative_to_date"
    POSITIVE_SIGNAL = "positive_signal"
    GRAM_STAIN = "gram_stain"
    ORGANISM_IDENTIFIED = "organism_identified"
    CONFIRMATORY_POSITIVE = "confirmatory_positive"
    CONFIRMATORY_NEGATIVE = "confirmatory_negative"
    FINAL_NEGATIVE = "final_negative"


class GramResult(ParseableEnum):
    GRAM_POSITIVE_COCCI = "gram_positive_cocci"
    GRAM_POSITIVE_RODS = "gram_positive_rods"
    GRAM_NEGATIVE_RODS = "gram_negative_rods"
    GRAM_NEGATIVE_COCCI = "gram_negative_cocci"
    YEAST = "yeast"
    NO_ORGANISMS_SEEN = "no_organisms_seen"


class SiblingState(ParseableEnum):
    IN_STOCK = "in_stock"
    ISSUED = "issued"
    TRANSFUSED = "transfused"
    DISCARDED = "discarded"
    EXPIRED = "expired"


class Disposition(ParseableEnum):
    NONE = "none"
    QUARANTINE = "quarantine"
    DISCARD = "discard"
    RECALL_NOTICE = "recall_notice"
    LOOKBACK_REFERRAL = "lookback_referral"
    RELEASE = "release"
    NO_ACTION = "no_action"


# Organism catalogue: expected Gram morphology and whether it is
# ordinary skin flora, the usual source of a false-positive bottle
# contaminated at sampling rather than in the bag.
ORGANISMS: dict[str, tuple[GramResult, bool]] = {
    "staphylococcus_epidermidis": (GramResult.GRAM_POSITIVE_COCCI, True),
    "staphylococcus_hominis": (GramResult.GRAM_POSITIVE_COCCI, True),
    "cutibacterium_acnes": (GramResult.GRAM_POSITIVE_RODS, True),
    "micrococcus_luteus": (GramResult.GRAM_POSITIVE_COCCI, True),
    "staphylococcus_aureus": (GramResult.GRAM_POSITIVE_COCCI, False),
    "streptococcus_agalactiae": (GramResult.GRAM_POSITIVE_COCCI, False),
    "bacillus_cereus": (GramResult.GRAM_POSITIVE_RODS, False),
    "escherichia_coli": (GramResult.GRAM_NEGATIVE_RODS, False),
    "klebsiella_pneumoniae": (GramResult.GRAM_NEGATIVE_RODS, False),
    "serratia_marcescens": (GramResult.GRAM_NEGATIVE_RODS, False),
    "pseudomonas_aeruginosa": (GramResult.GRAM_NEGATIVE_RODS, False),
    "candida_albicans": (GramResult.YEAST, False),
}
SKIN_FLORA = frozenset(name for name, (_, skin) in ORGANISMS.items() if skin)


def normalise_organism(name: str, *, allow_blank: bool = False) -> str:
    cleaned = name.strip().lower().replace(" ", "_").replace("-", "_")
    if allow_blank and not cleaned:
        return ""
    if cleaned not in ORGANISMS:
        reject(f"unknown organism {name!r}; expected one of {', '.join(sorted(ORGANISMS))}",
               "unknown_organism")
    return cleaned


def is_skin_flora(organism: str) -> bool:
    return normalise_organism(organism) in SKIN_FLORA


def _hours(start: datetime, end: datetime) -> Fraction:
    return Fraction(int((end - start).total_seconds()), 3600)


@dataclass(frozen=True)
class ScreeningSample(Noted):
    """One platelet unit or pool sampled into culture bottles."""

    sample_id: str
    unit_id: str
    donation_id: str
    unit_kind: UnitKind
    collected_at: datetime
    sampled_at: datetime
    inoculated_at: datetime
    aerobic_volume_ml: int
    anaerobic_volume_ml: int = 0
    incubation_temp_tenths_c: int = 360
    status: SampleStatus = SampleStatus.INCUBATING
    classification: Classification = Classification.PENDING
    patient_organism: str = ""
    transfused: bool = False
    actor: str = ""

    @property
    def total_volume_ml(self) -> int:
        return self.aerobic_volume_ml + self.anaerobic_volume_ml

    @property
    def bottles(self) -> Bottle:
        return Bottle.BOTH if self.anaerobic_volume_ml else Bottle.AEROBIC

    @property
    def sample_delay_hours(self) -> Fraction:
        return _hours(self.collected_at, self.inoculated_at)


def validate_sample(sample: ScreeningSample) -> ScreeningSample:
    for moment in (sample.collected_at, sample.sampled_at, sample.inoculated_at):
        require_aware(moment)
    require_int_range(sample.aerobic_volume_ml, "aerobic_volume_ml", minimum=4, maximum=10,
                      code="bacterial_bottle_volume_out_of_range")
    if sample.anaerobic_volume_ml:
        require_int_range(sample.anaerobic_volume_ml, "anaerobic_volume_ml", minimum=4,
                          maximum=10, code="bacterial_bottle_volume_out_of_range")
    require_int_range(sample.incubation_temp_tenths_c, "incubation_temp_tenths_c",
                      minimum=350, maximum=370, code="bacterial_incubation_temp_out_of_range")
    if sample.sampled_at <= sample.collected_at or sample.inoculated_at < sample.sampled_at:
        reject("sampling and inoculation must follow collection, in that order",
               "bacterial_sample_order")
    earliest = sample.collected_at + timedelta(hours=MIN_SAMPLE_DELAY_HOURS)
    if sample.inoculated_at < earliest:
        reject("inoculation before 24 hours post collection misses lag-phase organisms",
               "bacterial_sample_too_early")
    patient = normalise_organism(sample.patient_organism, allow_blank=True)
    if patient and not sample.transfused:
        reject("a patient organism implies the unit was transfused",
               "bacterial_patient_organism_without_transfusion")
    return cleaned_record(sample, sample_id=require_identifier, unit_id=require_identifier,
                          donation_id=require_identifier, patient_organism=patient)


@dataclass(frozen=True)
class CultureEvent(Noted):
    """One observation over a sample's incubation."""

    event_id: str
    sample_id: str
    kind: EventKind
    bottle: Bottle
    occurred_at: datetime
    organism: str = ""
    gram_result: str = ""
    actor: str = ""


def validate_event(event: CultureEvent) -> CultureEvent:
    require_aware(event.occurred_at)
    organism = normalise_organism(event.organism, allow_blank=True)
    gram = GramResult.parse(event.gram_result).value if event.gram_result.strip() else ""
    needs_organism = event.kind in {EventKind.ORGANISM_IDENTIFIED,
                                    EventKind.CONFIRMATORY_POSITIVE}
    if needs_organism and not organism:
        reject(f"{event.kind.value} must name the organism", "bacterial_organism_required")
    if organism and not needs_organism:
        reject(f"{event.kind.value} does not carry an organism", "bacterial_organism_unexpected")
    if event.kind is EventKind.GRAM_STAIN and not gram:
        reject("a Gram stain must record its morphology", "bacterial_gram_required")
    if gram and event.kind is not EventKind.GRAM_STAIN:
        reject(f"{event.kind.value} does not carry a Gram result", "bacterial_gram_unexpected")
    if event.kind is EventKind.POSITIVE_SIGNAL and event.bottle is Bottle.NONE:
        reject("a positive signal must name the bottle that flagged",
               "bacterial_bottle_required")
    if event.kind in {EventKind.NEGATIVE_TO_DATE, EventKind.FINAL_NEGATIVE} \
            and event.bottle is not Bottle.NONE:
        reject(f"{event.kind.value} covers every bottle; bottle must be none",
               "bacterial_bottle_unexpected")
    return cleaned_record(event, event_id=require_identifier, sample_id=require_identifier,
                          organism=organism, gram_result=gram)


@dataclass(frozen=True)
class SiblingUnit(Noted):
    """A component from the same donation a positive may implicate."""

    sample_id: str
    unit_id: str
    donation_id: str
    state: SiblingState
    disposition: Disposition = Disposition.NONE
    hospital_id: str = ""
    actor: str = ""


def validate_sibling(sibling: SiblingUnit) -> SiblingUnit:
    if sibling.state in {SiblingState.ISSUED, SiblingState.TRANSFUSED} \
            and not sibling.hospital_id.strip():
        reject("an issued or transfused sibling must name its hospital",
               "bacterial_hospital_required")
    hospital = require_identifier(sibling.hospital_id, "hospital_id") \
        if sibling.hospital_id.strip() else ""
    return cleaned_record(sibling, sample_id=require_identifier, unit_id=require_identifier,
                          donation_id=require_identifier, hospital_id=hospital)
