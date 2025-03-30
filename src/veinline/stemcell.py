"""Cord blood / stem cell registry: units, HLA typing, matching, dose.

A cord unit is collected once, processed, and cryopreserved until a
recipient search selects it; unlike a red-cell unit it may wait in a
tank for years, so the registry records where it physically sits
(tank and position) beside the counts that decide whether it can
engraft a given recipient. Two questions decide a search, and both
are exact arithmetic here, never estimates:

- HLA match grade over the A, B, and DRB1 loci (two alleles each):
  6/6, 5/6, or 4/6 allele matches, counted with multiplicity, so a
  homozygous recipient matched by one copy scores one at that locus.
- Cell dose per kilogram of recipient weight: total nucleated cells
  (TNC) and CD34+ cells against fixed adequacy thresholds.

HLA typing is a closed panel, like the molecular panel in
``genotyping``: an allele the registry does not list is refused with
``unknown_hla_allele``, never guessed at or truncated to a broader
specificity. ABO/Rh is recorded and may filter a search, but it does
not decide adequacy: ABO-mismatched cord transplants are routine
clinical practice, unlike the HLA and dose floors.
"""

from __future__ import annotations

from dataclasses import dataclass

from veinline.failures import reject

# The closed allele panel per locus, as the suffix after the star.
# These are the common alleles the registry types at two-field
# resolution; anything else is a typing the service cannot record
# until the panel is extended deliberately in code.
HLA_PANEL: dict[str, frozenset[str]] = {
    "A": frozenset({"01:01", "02:01", "02:05", "03:01", "11:01", "23:01", "24:02",
                    "26:01", "29:02", "30:01", "30:02", "31:01", "32:01", "33:01",
                    "68:01", "68:02", "74:01"}),
    "B": frozenset({"07:02", "08:01", "13:02", "14:02", "15:01", "15:03", "18:01",
                    "27:05", "35:01", "35:03", "38:01", "39:01", "40:01", "40:02",
                    "44:02", "44:03", "49:01", "51:01", "57:01", "58:01"}),
    "DR": frozenset({"01:01", "01:02", "03:01", "04:01", "04:02", "04:04", "04:05",
                     "07:01", "08:01", "08:03", "09:01", "10:01", "11:01", "11:04",
                     "12:01", "13:01", "13:02", "13:03", "14:01", "14:04", "15:01",
                     "15:02", "16:01"}),
}

ALLELES_PER_LOCUS = 2

# Canonical spelling prefix per locus; DR is the DRB1 gene, and both
# spellings are accepted on input, stored as DRB1.
_HLA_PREFIX = {"A": "A", "B": "B", "DR": "DRB1"}
_HLA_ALIASES = {"A": "A", "B": "B", "DR": "DR", "DRB1": "DR"}


@dataclass(frozen=True)
class HlaTyping:
    """Diploid HLA-A/B/DR typing: two alleles per locus, canonical form."""

    a: tuple[str, str]
    b: tuple[str, str]
    dr: tuple[str, str]

    def loci(self) -> tuple[tuple[str, tuple[str, str]], ...]:
        return (("A", self.a), ("B", self.b), ("DR", self.dr))

    def describe(self) -> str:
        return " ".join(f"{_HLA_PREFIX[locus]} {'/'.join(pair)}" for locus, pair in self.loci())


def _checked_allele(locus: str, allele: str) -> str:
    """Canonical ``PREFIX*suffix`` for one allele, refusing off-panel ones."""
    cleaned = allele.strip().upper()
    prefix, star, suffix = cleaned.partition("*")
    if star:
        if _HLA_ALIASES.get(prefix) != locus:
            reject(f"allele {allele!r} is not an HLA-{locus} allele", "hla_locus_mismatch")
    else:
        suffix = cleaned
    if suffix not in HLA_PANEL[locus]:
        known = ", ".join(sorted(HLA_PANEL[locus]))
        reject(f"allele {allele!r} is not on the HLA-{locus} panel; expected {known}",
               "unknown_hla_allele")
    return f"{_HLA_PREFIX[locus]}*{suffix}"


def validate_hla(typing: HlaTyping) -> HlaTyping:
    """Normalise a typing: canonical alleles, sorted within each locus.

    Sorting makes the same diploid result recorded in either order the
    same stored fact. Homozygosity (the same allele twice) is a real
    typing, not a duplicate to refuse.
    """
    pairs = []
    for locus, pair in typing.loci():
        checked = sorted(_checked_allele(locus, allele) for allele in pair)
        pairs.append((checked[0], checked[1]))
    return HlaTyping(a=pairs[0], b=pairs[1], dr=pairs[2])


def parse_hla_pair(text: str, locus: str) -> tuple[str, str]:
    """Parse ``02:01,03:01`` (or slash-separated) as operators write it."""
    parts = text.replace("/", ",").split(",")
    cleaned = [part.strip() for part in parts if part.strip()]
    if len(cleaned) != ALLELES_PER_LOCUS:
        reject(f"HLA-{locus} typing {text!r} must name exactly two alleles",
               "malformed_hla_typing")
    return (cleaned[0], cleaned[1])


def parse_hla_typing(a_text: str, b_text: str, dr_text: str) -> HlaTyping:
    """Build and validate a typing from its three CLI spellings."""
    return validate_hla(HlaTyping(a=parse_hla_pair(a_text, "A"),
                                  b=parse_hla_pair(b_text, "B"),
                                  dr=parse_hla_pair(dr_text, "DR")))
