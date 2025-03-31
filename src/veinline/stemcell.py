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

from dataclasses import dataclass, replace
from datetime import datetime

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    require_float_range,
    require_identifier,
    require_int_range,
    require_text,
)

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


class ProcessingStatus(ParseableEnum):
    """Where a unit is in processing; only cryopreserved units search."""

    COLLECTED = "collected"
    VOLUME_REDUCED = "volume_reduced"
    CRYOPRESERVED = "cryopreserved"
    QUARANTINED = "quarantined"


class CordUnitStatus(ParseableEnum):
    """Registry lifecycle: available, held for a recipient, or discarded."""

    AVAILABLE = "available"
    RESERVED = "reserved"
    DISCARDED = "discarded"


class DiscardReason(ParseableEnum):
    """Closed discard reasons; ``other`` needs the detail in notes."""

    LOW_CELL_COUNT = "low_cell_count"
    INSUFFICIENT_VOLUME = "insufficient_volume"
    CONTAMINATION = "contamination"
    MATERNAL_INFECTIOUS_MARKER = "maternal_infectious_marker"
    HAEMOLYSIS = "haemolysis"
    CLOTTED = "clotted"
    HLA_TYPING_FAILURE = "hla_typing_failure"
    CONSENT_WITHDRAWN = "consent_withdrawn"
    STORAGE_FAILURE = "storage_failure"
    OTHER = "other"


@dataclass(frozen=True)
class CordUnit:
    """One banked cord blood unit and everything a search decides on.

    HLA alleles are flat columns (``hla_a_one`` ...) so the record
    maps to its table field for field; ``hla`` reassembles the typing.
    Cryostorage tank/position are present exactly when the unit is
    cryopreserved, and the reservation fields exactly when reserved:
    ``validate_unit`` enforces both, so no state is half-recorded.
    """

    unit_id: str
    collected_at: datetime
    collection_site: str
    volume_ml: int
    total_nucleated_cells: int
    cd34_cells: int
    hla_a_one: str
    hla_a_two: str
    hla_b_one: str
    hla_b_two: str
    hla_dr_one: str
    hla_dr_two: str
    blood_group: BloodGroup
    processing_status: ProcessingStatus = ProcessingStatus.CRYOPRESERVED
    status: CordUnitStatus = CordUnitStatus.AVAILABLE
    cryo_tank: str | None = None
    cryo_position: str | None = None
    reserved_for: str | None = None
    reserved_at: datetime | None = None
    discard_reason: DiscardReason | None = None
    notes: str = ""

    @property
    def hla(self) -> HlaTyping:
        return HlaTyping(a=(self.hla_a_one, self.hla_a_two),
                         b=(self.hla_b_one, self.hla_b_two),
                         dr=(self.hla_dr_one, self.hla_dr_two))

    @property
    def searchable(self) -> bool:
        """True when a recipient search may offer this unit."""
        return (self.status is CordUnitStatus.AVAILABLE
                and self.processing_status is ProcessingStatus.CRYOPRESERVED)


def _optional_label(value: str | None, field: str) -> str | None:
    return None if value is None else require_text(value, field)


def validate_unit(unit: CordUnit) -> CordUnit:
    """Normalise a unit, refusing counts and states that cannot be real."""
    require_aware(unit.collected_at)
    unit_id = require_identifier(unit.unit_id, "unit_id")
    site = require_text(unit.collection_site, "collection_site",
                        message="collection site must not be blank")
    require_int_range(unit.volume_ml, "volume_ml", minimum=10, maximum=300,
                      message=f"cord volume {unit.volume_ml} ml is outside 10..300",
                      code="implausible_cord_volume")
    require_int_range(unit.total_nucleated_cells, "total_nucleated_cells",
                      minimum=10_000_000, maximum=5_000_000_000,
                      message="total nucleated cell count is outside the recordable range",
                      code="implausible_tnc")
    require_int_range(unit.cd34_cells, "cd34_cells", minimum=0, maximum=50_000_000,
                      message="CD34 cell count is outside the recordable range",
                      code="implausible_cd34")
    if unit.cd34_cells > unit.total_nucleated_cells:
        reject("CD34 cells are a subset of total nucleated cells and cannot exceed them",
               "cd34_exceeds_tnc")
    typing = validate_hla(unit.hla)
    tank = _optional_label(unit.cryo_tank, "cryo_tank")
    position = _optional_label(unit.cryo_position, "cryo_position")
    frozen = unit.processing_status is ProcessingStatus.CRYOPRESERVED
    if frozen and (tank is None or position is None):
        reject("a cryopreserved unit needs its tank and position", "cryostorage_missing")
    if not frozen and (tank is not None or position is not None):
        reject("only a cryopreserved unit has a tank position", "cryostorage_unexpected")
    reserved_for = _optional_label(unit.reserved_for, "reserved_for")
    if unit.reserved_at is not None:
        require_aware(unit.reserved_at)
    if unit.status is CordUnitStatus.RESERVED and (reserved_for is None
                                                    or unit.reserved_at is None):
        reject("a reserved unit needs its recipient and reservation time",
               "reservation_incomplete")
    if unit.status is not CordUnitStatus.RESERVED and (reserved_for is not None
                                                        or unit.reserved_at is not None):
        reject("only a reserved unit carries reservation fields", "reservation_unexpected")
    if unit.status is CordUnitStatus.DISCARDED and unit.discard_reason is None:
        reject("a discarded unit needs its discard reason", "discard_reason_missing")
    if unit.status is not CordUnitStatus.DISCARDED and unit.discard_reason is not None:
        reject("only a discarded unit carries a discard reason", "discard_reason_unexpected")
    return replace(unit, unit_id=unit_id, collection_site=site,
                   hla_a_one=typing.a[0], hla_a_two=typing.a[1],
                   hla_b_one=typing.b[0], hla_b_two=typing.b[1],
                   hla_dr_one=typing.dr[0], hla_dr_two=typing.dr[1],
                   cryo_tank=tank, cryo_position=position, reserved_for=reserved_for,
                   notes=unit.notes.strip())


def require_recipient_weight(weight_kg: float) -> float:
    """Recipient weight for dose arithmetic, in the recordable range."""
    return require_float_range(weight_kg, "recipient_weight_kg", minimum=2.0, maximum=200.0,
                               message=f"recipient weight {weight_kg} kg is outside 2..200",
                               code="implausible_recipient_weight")
