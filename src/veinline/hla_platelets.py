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
