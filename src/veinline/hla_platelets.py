"""HLA-matched platelet support: typing, antibodies, CCI, matching.

Platelets carry HLA class I (A and B loci) but not class II, so a
patient with anti-HLA antibodies can destroy random-donor platelets
within hours and become refractory: the count does not rise. This
module answers, exactly and without floats: the patient's and each
donor's HLA-A/B alleles on the closed ``stemcell`` panel (off-panel
alleles refused, never truncated); the antibody specificities and
panel-reactive antibody (PRA) percentage as an exact fraction; and
whether a transfusion worked, via the corrected count increment
(CCI). Donor selection grades typed donors A/BU/BX/C/D by mismatched
antigens, excludes antibody-targeted antigens, and ranks the rest.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.stemcell import HLA_PANEL, parse_hla_pair
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_int_range, require_text

PLATELET_LOCI = ("A", "B")


@dataclass(frozen=True)
class PlateletHlaTyping:
    """Diploid HLA-A/B typing: two alleles per locus, canonical form."""

    a: tuple[str, str]
    b: tuple[str, str]

    def loci(self) -> tuple[tuple[str, tuple[str, str]], ...]:
        return (("A", self.a), ("B", self.b))

    @property
    def antigens(self) -> tuple[str, ...]:
        """Distinct antigens expressed, A locus first, number order."""
        found = {antigen_of(allele) for _, pair in self.loci() for allele in pair}
        return tuple(sorted(found, key=_antigen_key))

    def describe(self) -> str:
        return " ".join(f"{locus} {'/'.join(pair)}" for locus, pair in self.loci())


def _antigen_key(antigen: str) -> tuple[str, int]:
    return (antigen[0], int(antigen[1:]))


def antigen_of(allele: str) -> str:
    """Antigen label of a canonical allele: ``A*02:01`` expresses A2.

    Platelet matching and antibody specificities work at antigen
    level -- the first allele field -- because that is the level at
    which anti-HLA antibodies recognise their target.
    """
    locus, _, suffix = allele.partition("*")
    return f"{locus}{int(suffix.split(':')[0])}"


def _checked_platelet_allele(locus: str, allele: str) -> str:
    cleaned = allele.strip().upper()
    prefix, star, suffix = cleaned.partition("*")
    if star and prefix != locus:
        reject(f"allele {allele!r} is not an HLA-{locus} allele", "hla_locus_mismatch")
    if not star:
        suffix = cleaned
    if suffix not in HLA_PANEL[locus]:
        known = ", ".join(sorted(HLA_PANEL[locus]))
        reject(f"allele {allele!r} is not on the HLA-{locus} panel; expected {known}",
               "unknown_hla_allele")
    return f"{locus}*{suffix}"


def validate_platelet_typing(typing: PlateletHlaTyping) -> PlateletHlaTyping:
    """Normalise a typing: canonical alleles, sorted within each locus."""
    pairs = [tuple(sorted(_checked_platelet_allele(locus, allele) for allele in pair))
             for locus, pair in typing.loci()]
    return PlateletHlaTyping(a=(pairs[0][0], pairs[0][1]), b=(pairs[1][0], pairs[1][1]))


def parse_platelet_typing(a_text: str, b_text: str) -> PlateletHlaTyping:
    """Build and validate a typing from its two CLI spellings."""
    return validate_platelet_typing(PlateletHlaTyping(
        a=parse_hla_pair(a_text, "A"), b=parse_hla_pair(b_text, "B")))


@dataclass(frozen=True)
class PatientHlaTyping:
    """One patient's stored HLA-A/B typing, replaced whole on re-type."""

    patient_ref: str
    hla_a_one: str
    hla_a_two: str
    hla_b_one: str
    hla_b_two: str
    typed_at: datetime
    notes: str = ""

    @property
    def typing(self) -> PlateletHlaTyping:
        return PlateletHlaTyping(a=(self.hla_a_one, self.hla_a_two),
                                 b=(self.hla_b_one, self.hla_b_two))


@dataclass(frozen=True)
class DonorHlaTyping:
    """One donor's stored HLA-A/B typing, replaced whole on re-type."""

    donor_id: str
    hla_a_one: str
    hla_a_two: str
    hla_b_one: str
    hla_b_two: str
    typed_at: datetime
    notes: str = ""

    @property
    def typing(self) -> PlateletHlaTyping:
        return PlateletHlaTyping(a=(self.hla_a_one, self.hla_a_two),
                                 b=(self.hla_b_one, self.hla_b_two))


def validate_patient_typing(record: PatientHlaTyping) -> PatientHlaTyping:
    require_aware(record.typed_at)
    ref = require_text(record.patient_ref, "patient_ref",
                       message="patient reference must not be blank")
    checked = validate_platelet_typing(record.typing)
    return PatientHlaTyping(ref, checked.a[0], checked.a[1], checked.b[0], checked.b[1],
                            record.typed_at, record.notes.strip())


def validate_donor_typing(record: DonorHlaTyping) -> DonorHlaTyping:
    require_aware(record.typed_at)
    donor_id = require_identifier(record.donor_id, "donor_id")
    checked = validate_platelet_typing(record.typing)
    return DonorHlaTyping(donor_id, checked.a[0], checked.a[1], checked.b[0], checked.b[1],
                          record.typed_at, record.notes.strip())


# Every antigen the closed panel can express: the only specificities
# an antibody panel may name, so a typo'd specificity cannot silently
# exclude no donor at all.
KNOWN_SPECIFICITIES = frozenset(
    f"{locus}{int(suffix.split(':')[0])}"
    for locus in PLATELET_LOCI for suffix in HLA_PANEL[locus])


def parse_specificities(text: str) -> tuple[str, ...]:
    """Parse ``A2,B44`` antibody specificities, refusing unknown ones."""
    names = [part.strip().upper() for part in text.split(",") if part.strip()]
    return validate_specificities(tuple(names))


def validate_specificities(names: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(name.strip().upper() for name in names)
    if len(set(cleaned)) != len(cleaned):
        reject("an antibody specificity must not repeat within one panel",
               "duplicate_hla_specificity")
    unknown = sorted(set(cleaned) - KNOWN_SPECIFICITIES)
    if unknown:
        reject(f"unknown HLA specificity {', '.join(unknown)}; the panel expresses "
               f"{', '.join(sorted(KNOWN_SPECIFICITIES, key=_antigen_key))}",
               "unknown_hla_specificity")
    return tuple(sorted(cleaned, key=_antigen_key))


class Sensitisation(ParseableEnum):
    """Breadth of anti-HLA sensitisation from the PRA percentage."""

    UNSENSITISED = "unsensitised"
    SENSITISED = "sensitised"
    HIGHLY_SENSITISED = "highly_sensitised"


# At or above this PRA a patient reacts against most of the donor
# pool and matched/antigen-negative support is planned, not improvised.
HIGHLY_SENSITISED_PRA = Fraction(80)


@dataclass(frozen=True)
class AntibodyPanel:
    """One anti-HLA antibody screen: specificities and panel reactivity.

    ``panel_reactive`` of ``panel_total`` panel cells reacted; the PRA
    percentage is derived from those counts exactly, never recorded
    as a rounded number somebody typed.
    """

    panel_id: str
    patient_ref: str
    specificities: tuple[str, ...]
    panel_reactive: int
    panel_total: int
    tested_at: datetime
    notes: str = ""

    @property
    def pra_percent(self) -> Fraction:
        return Fraction(self.panel_reactive * 100, self.panel_total)

    @property
    def sensitisation(self) -> Sensitisation:
        if self.pra_percent >= HIGHLY_SENSITISED_PRA:
            return Sensitisation.HIGHLY_SENSITISED
        return Sensitisation.SENSITISED if self.panel_reactive else Sensitisation.UNSENSITISED


def validate_antibody_panel(panel: AntibodyPanel) -> AntibodyPanel:
    require_aware(panel.tested_at)
    panel_id = require_identifier(panel.panel_id, "panel_id")
    ref = require_text(panel.patient_ref, "patient_ref",
                       message="patient reference must not be blank")
    total = require_int_range(panel.panel_total, "panel_total", minimum=1, maximum=1000,
                              message="antibody panel must test 1..1000 cells",
                              code="implausible_panel_total")
    reactive = require_int_range(panel.panel_reactive, "panel_reactive", minimum=0,
                                 maximum=total,
                                 message="reactive cells cannot exceed the panel tested",
                                 code="implausible_panel_reactive")
    specificities = validate_specificities(panel.specificities)
    if specificities and not reactive:
        reject("named specificities with no reactive panel cell is inconsistent",
               "specificity_without_reactivity")
    if reactive and not specificities:
        reject("a reactive panel must name the specificities it found",
               "reactivity_without_specificity")
    return replace(panel, panel_id=panel_id, patient_ref=ref, specificities=specificities,
                   panel_reactive=reactive, panel_total=total, notes=panel.notes.strip())


def check_specificities_not_self(typing: PlateletHlaTyping, panel: AntibodyPanel) -> None:
    """Refuse an antibody against the patient's own antigen.

    That pairing is a recording error (or a mislabelled sample), and
    letting it stand would exclude every correctly matched donor.
    """
    own = sorted(set(typing.antigens) & set(panel.specificities), key=_antigen_key)
    if own:
        reject(f"antibody specificity {', '.join(own)} targets the patient's own antigen",
               "antibody_against_self")


class CciTiming(ParseableEnum):
    """When the post-transfusion count was taken.

    The one-hour count measures recovery -- platelets destroyed by
    antibody never circulate -- while the 24-hour count measures
    survival, which consumption (bleeding, sepsis, splenomegaly)
    shortens even without antibody. The thresholds differ because
    the questions differ.
    """

    ONE_HOUR = "one_hour"
    TWENTY_FOUR_HOUR = "twenty_four_hour"

    @property
    def threshold(self) -> Fraction:
        """CCI below this is a poor increment for this timing."""
        return Fraction(7500) if self is CciTiming.ONE_HOUR else Fraction(4500)


@dataclass(frozen=True)
class CciEpisode:
    """One platelet transfusion judged by its count increment.

    Counts are x10^9/L, body-surface area m2, and dose x10^11
    platelets transfused -- all exact fractions, so the CCI
    ``increment x BSA / dose`` (with the x1000 converting the count
    to per-microlitre) never rounds at the threshold.
    """

    episode_id: str
    patient_ref: str
    transfused_at: datetime
    timing: CciTiming
    pre_count: Fraction
    post_count: Fraction
    bsa_m2: Fraction
    dose_e11: Fraction
    notes: str = ""

    @property
    def increment(self) -> Fraction:
        return self.post_count - self.pre_count

    @property
    def cci(self) -> Fraction:
        return self.increment * 1000 * self.bsa_m2 / self.dose_e11

    @property
    def poor(self) -> bool:
        return self.cci < self.timing.threshold


def _fraction_range(value: Fraction, field: str, low: Fraction, high: Fraction,
                    code: str) -> Fraction:
    if not low <= value <= high:
        reject(f"{field} {value} is outside the recordable range {low}..{high}", code)
    return value


def validate_cci_episode(episode: CciEpisode) -> CciEpisode:
    require_aware(episode.transfused_at)
    episode_id = require_identifier(episode.episode_id, "episode_id")
    ref = require_text(episode.patient_ref, "patient_ref",
                       message="patient reference must not be blank")
    _fraction_range(episode.pre_count, "pre_count", Fraction(0), Fraction(2000),
                    "implausible_platelet_count")
    _fraction_range(episode.post_count, "post_count", Fraction(0), Fraction(2000),
                    "implausible_platelet_count")
    _fraction_range(episode.bsa_m2, "bsa_m2", Fraction(1, 5), Fraction(3),
                    "implausible_bsa")
    _fraction_range(episode.dose_e11, "dose_e11", Fraction(1, 2), Fraction(10),
                    "implausible_platelet_dose")
    return replace(episode, episode_id=episode_id, patient_ref=ref,
                   notes=episode.notes.strip())


class RefractorinessStatus(ParseableEnum):
    NO_EPISODES = "no_episodes"
    ADEQUATE = "adequate"
    POOR_RESPONSE = "poor_response"
    REFRACTORY = "refractory"


# Refractoriness is a pattern, not one bad increment: this many
# consecutive poor one-hour CCIs, with no adequate one-hour recovery
# between them, is the service's definition.
REFRACTORY_POOR_STREAK = 2


@dataclass(frozen=True)
class RefractorinessAssessment:
    """The CCI pattern for one patient, derived from every episode."""

    status: RefractorinessStatus
    episodes: int
    latest_episode_id: str | None
    latest_timing: CciTiming | None
    latest_cci: Fraction | None
    poor_one_hour: int
    poor_twenty_four_hour: int
    consecutive_poor_one_hour: int
    reason_codes: tuple[str, ...]

    @property
    def refractory(self) -> bool:
        return self.status is RefractorinessStatus.REFRACTORY


def assess_refractoriness(episodes: tuple[CciEpisode, ...]) -> RefractorinessAssessment:
    """Judge the episode pattern; the latest episode decides adequacy.

    Two consecutive poor one-hour increments mean refractory whatever
    a later 24-hour count says, because recovery is the antibody
    question. A single poor increment, or poor 24-hour survival with
    adequate recovery, is a poor response to investigate -- bleeding
    and consumption first -- not yet an HLA-matching problem.
    """
    ordered = tuple(sorted(episodes, key=lambda e: (e.transfused_at, e.episode_id)))
    if not ordered:
        return RefractorinessAssessment(
            RefractorinessStatus.NO_EPISODES, 0, None, None, None, 0, 0, 0,
            ("no_cci_episodes",))
    one_hour = [episode for episode in ordered if episode.timing is CciTiming.ONE_HOUR]
    streak = 0
    for episode in reversed(one_hour):
        if not episode.poor:
            break
        streak += 1
    poor_1h = sum(episode.poor for episode in one_hour)
    poor_24h = sum(episode.poor for episode in ordered
                   if episode.timing is CciTiming.TWENTY_FOUR_HOUR)
    latest = ordered[-1]
    reasons: tuple[str, ...]
    if streak >= REFRACTORY_POOR_STREAK:
        status, reasons = RefractorinessStatus.REFRACTORY, ("consecutive_poor_one_hour_cci",)
    elif latest.poor:
        status = RefractorinessStatus.POOR_RESPONSE
        reasons = ("poor_one_hour_cci",) if latest.timing is CciTiming.ONE_HOUR \
            else ("poor_twenty_four_hour_cci",)
    else:
        status, reasons = RefractorinessStatus.ADEQUATE, ()
    return RefractorinessAssessment(
        status, len(ordered), latest.episode_id, latest.timing, latest.cci,
        poor_1h, poor_24h, streak, reasons)


class PlateletMatchGrade(ParseableEnum):
    """Duquesne match grade by mismatched donor antigens.

    A: no mismatched antigen. BU: one mismatch, cross-reactive with
    a patient antigen. BX: one mismatch, not cross-reactive. C: two
    mismatches. D: three or four. A and BU are the grades a service
    plans on; BX is usable, C and D are last resorts.
    """

    A = "A"
    BU = "BU"
    BX = "BX"
    C = "C"
    D = "D"

    @property
    def rank(self) -> int:
        return _GRADE_RANKS[self]


_GRADE_RANKS = {PlateletMatchGrade.A: 0, PlateletMatchGrade.BU: 1,
                PlateletMatchGrade.BX: 2, PlateletMatchGrade.C: 3,
                PlateletMatchGrade.D: 4}

# Cross-reactive groups (CREGs): antigens sharing public epitopes, so
# a mismatch inside the patient's own group is the lesser offence the
# BU grade records. This is the service's closed table over the
# panel antigens; an antigen may sit in more than one group.
CROSS_REACTIVE_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"A1", "A3", "A11", "A29", "A30", "A31"}),
    frozenset({"A2", "A23", "A24", "A68"}),
    frozenset({"A26", "A33"}),
    frozenset({"A29", "A30", "A31", "A32", "A33", "A74"}),
    frozenset({"B18", "B35", "B51"}),
    frozenset({"B7", "B13", "B27", "B40"}),
    frozenset({"B8", "B14", "B18", "B38", "B39"}),
    frozenset({"B13", "B40", "B44", "B49"}),
    frozenset({"B15", "B57", "B58"}),
)


def _cross_reactive(mismatched: str, patient_antigens: tuple[str, ...]) -> bool:
    return any(mismatched in group and set(patient_antigens) & group
               for group in CROSS_REACTIVE_GROUPS)


class CrossmatchResult(ParseableEnum):
    """Platelet crossmatch of this donor against the patient's serum."""

    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    NOT_TESTED = "not_tested"


@dataclass(frozen=True)
class DonorMatch:
    """One typed donor judged for one patient, grade and exclusions."""

    donor_id: str
    grade: PlateletMatchGrade
    mismatched_antigens: tuple[str, ...]
    cross_reactive_antigens: tuple[str, ...]
    antibody_conflicts: tuple[str, ...]
    crossmatch: CrossmatchResult = CrossmatchResult.NOT_TESTED

    @property
    def mismatch_count(self) -> int:
        return len(self.mismatched_antigens)

    @property
    def antigen_negative(self) -> bool:
        """True when the donor carries nothing the patient targets."""
        return not self.antibody_conflicts

    @property
    def selectable(self) -> bool:
        """Antigen-negative and not crossmatch-incompatible."""
        return self.antigen_negative and self.crossmatch is not CrossmatchResult.INCOMPATIBLE

    @property
    def reason_codes(self) -> tuple[str, ...]:
        reasons = []
        if self.antibody_conflicts:
            reasons.append("antibody_targeted_antigen")
        if self.crossmatch is CrossmatchResult.INCOMPATIBLE:
            reasons.append("crossmatch_incompatible")
        return tuple(reasons)


def grade_donor(patient: PlateletHlaTyping, donor: PlateletHlaTyping, *, donor_id: str,
                specificities: tuple[str, ...] = (),
                crossmatch: CrossmatchResult = CrossmatchResult.NOT_TESTED) -> DonorMatch:
    """Grade one donor: mismatched antigens, CREGs, antibody conflicts.

    Mismatches count distinct donor antigens the patient lacks, so a
    homozygous donor mismatched at one antigen counts one, and a
    donor allele the patient also carries never counts however the
    second allele differs. Antibody conflicts are separate from the
    grade: an A-grade donor cannot conflict (its antigens are the
    patient's own), but a BU donor still can, and then it is out.
    """
    patient_antigens = validate_platelet_typing(patient).antigens
    donor_antigens = validate_platelet_typing(donor).antigens
    mismatched = tuple(name for name in donor_antigens if name not in patient_antigens)
    cross = tuple(name for name in mismatched if _cross_reactive(name, patient_antigens))
    conflicts = tuple(name for name in donor_antigens if name in set(specificities))
    match len(mismatched):
        case 0:
            grade = PlateletMatchGrade.A
        case 1:
            grade = PlateletMatchGrade.BU if cross else PlateletMatchGrade.BX
        case 2:
            grade = PlateletMatchGrade.C
        case _:
            grade = PlateletMatchGrade.D
    return DonorMatch(donor_id, grade, mismatched, cross, conflicts, crossmatch)


@dataclass(frozen=True)
class PlateletSelection:
    """Ranked selectable donors beside the excluded, with reasons."""

    ranked: tuple[DonorMatch, ...]
    excluded: tuple[DonorMatch, ...]

    @property
    def best(self) -> DonorMatch | None:
        return self.ranked[0] if self.ranked else None

    @property
    def has_match(self) -> bool:
        return bool(self.ranked)


def select_donors(patient: PlateletHlaTyping,
                  donors: tuple[tuple[str, PlateletHlaTyping], ...], *,
                  specificities: tuple[str, ...] = (),
                  crossmatch: dict[str, CrossmatchResult] | None = None) -> PlateletSelection:
    """Rank typed donors for a patient, best first.

    Grade decides first; within a grade a crossmatch-compatible
    donor outranks an untested one, because compatibility is
    evidence and untested is merely hope. The donor identifier
    tie-break keeps the order stable between searches. Excluded
    donors (antibody-targeted or crossmatch-incompatible) are
    reported, not hidden, in the same grade order.
    """
    results = crossmatch or {}
    judged = [grade_donor(patient, typing, donor_id=donor_id, specificities=specificities,
                          crossmatch=results.get(donor_id, CrossmatchResult.NOT_TESTED))
              for donor_id, typing in donors]
    def order(match: DonorMatch) -> tuple[int, bool, int, str]:
        return (match.grade.rank, match.crossmatch is not CrossmatchResult.COMPATIBLE,
                match.mismatch_count, match.donor_id)
    ranked = tuple(sorted((m for m in judged if m.selectable), key=order))
    excluded = tuple(sorted((m for m in judged if not m.selectable), key=order))
    return PlateletSelection(ranked=ranked, excluded=excluded)
