"""Rare blood programme: rare phenotypes, frozen stock, requests.

A rare phenotype is a named absence a patient can have an antibody
against -- Rh-null, Bombay, Jr(a-) and their peers -- with a planning
frequency kept as an exact ``Fraction``. Frequencies are population-
dependent (Bombay is roughly 1 in 10,000 in South Asia, far rarer in
Europe), so the catalogue records a planning figure, never a claim
about every population. Registry entries, frozen units, thaw/wash
checks, and international requests all key off these definitions: a
claimant must be typed negative for every defining antigen, and an
untyped antigen never matches a search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.failures import reject
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_int_range,
    require_text,
)

# Extended profile, reporting order; names are case-sensitive.
RARE_ANTIGEN_ORDER = (
    "D", "C", "c", "E", "e", "K", "k", "Kpa", "Kpb", "Jsa", "Jsb",
    "Fya", "Fyb", "Jka", "Jkb", "S", "s", "U", "M", "N", "Lea", "Leb",
    "Lua", "Lub", "Vel", "Lan", "Ata", "Hy", "Joa", "Jra", "Coa", "Cob",
    "Ge2", "Lwa", "H", "A", "B", "P", "P1", "Pk",
)
RARE_ANTIGENS = frozenset(RARE_ANTIGEN_ORDER)

# At or below 1 in 1,000 a phenotype is rare for programme purposes.
RARE_FREQUENCY_CEILING = Fraction(1, 1000)
_COUNTRY_CODE = re.compile(r"[A-Z]{2}")


class RarePhenotypeCode(ParseableEnum):
    """Catalogue codes, in reporting order (rarest systems first)."""

    RH_NULL = "rh_null"
    BOMBAY = "bombay"
    JR_A_NEGATIVE = "jr_a_negative"
    D_DOUBLE_MINUS = "d_double_minus"
    P_PHENOTYPE = "p_phenotype"
    AT_A_NEGATIVE = "at_a_negative"
    LAN_NEGATIVE = "lan_negative"
    HY_NEGATIVE = "hy_negative"
    JO_A_NEGATIVE = "jo_a_negative"
    VEL_NEGATIVE = "vel_negative"
    JK_NULL = "jk_null"
    LU_NULL = "lu_null"


@dataclass(frozen=True)
class RarePhenotypeDefinition:
    """One named rare phenotype and what claiming it requires.

    ``negative_antigens`` are the tested absences that define the
    phenotype; a registry entry or frozen unit may carry further
    typed negatives beside them, never fewer. ``frequency`` is the
    exact planning share of donors expected to have the phenotype.
    """

    code: RarePhenotypeCode
    label: str
    system: str
    negative_antigens: tuple[str, ...]
    antibody: str
    frequency: Fraction

    @property
    def percent(self) -> Fraction:
        return self.frequency * 100

    @property
    def per_million(self) -> Fraction:
        return self.frequency * 1_000_000

    @property
    def one_in(self) -> Fraction:
        """Exact ``1 in N`` denominator of the planning frequency."""
        return Fraction(1, 1) / self.frequency

    @property
    def tier(self) -> str:
        return frequency_tier(self.frequency)

    def expected_in(self, donors_screened: int) -> Fraction:
        """Exact expected matches among ``donors_screened`` donors."""
        require_int_range(donors_screened, "donors_screened", minimum=0,
                          maximum=100_000_000)
        return self.frequency * donors_screened

    def donors_to_screen_for_one(self) -> Fraction:
        """Screening volume whose expectation is exactly one match."""
        return self.one_in


def frequency_tier(frequency: Fraction) -> str:
    """Stocking tier for a frequency; above the ceiling is not rare."""
    if not isinstance(frequency, Fraction) or not 0 < frequency <= 1:
        reject(f"frequency {frequency!r} is not an exact share in (0, 1]",
               "bad_rare_frequency")
    if frequency <= Fraction(1, 100_000):
        return "ultra_rare"
    if frequency <= Fraction(1, 10_000):
        return "very_rare"
    return "rare" if frequency <= RARE_FREQUENCY_CEILING else "not_rare"


def _definition(code: RarePhenotypeCode, label: str, system: str, negatives: str,
                *, antibody: str, denominator: int) -> RarePhenotypeDefinition:
    return RarePhenotypeDefinition(code, label, system, tuple(negatives.split()),
                                   antibody, Fraction(1, denominator))


# Planning frequencies: Rh-null ~1/6,000,000 and p ~1/1,000,000 are
# the textbook orders of magnitude; Bombay uses the South Asian
# figure because that is where Bombay donors are found; Vel- and
# Lu(a-b-) sit near 1/4,000 and 1/3,000 in European donors. Every
# entry is at or below the 1/1,000 rarity ceiling by construction.
RARE_PHENOTYPES: tuple[RarePhenotypeDefinition, ...] = (
    _definition(RarePhenotypeCode.RH_NULL, "Rh-null", "Rh", "D C c E e",
                antibody="anti-Rh29", denominator=6_000_000),
    _definition(RarePhenotypeCode.BOMBAY, "Bombay (Oh)", "H", "H A B",
                antibody="anti-H", denominator=10_000),
    _definition(RarePhenotypeCode.JR_A_NEGATIVE, "Jr(a-)", "JR", "Jra",
                antibody="anti-Jra", denominator=100_000),
    _definition(RarePhenotypeCode.D_DOUBLE_MINUS, "D--", "Rh", "C c E e",
                antibody="anti-Rh17", denominator=100_000),
    _definition(RarePhenotypeCode.P_PHENOTYPE, "p (PP1Pk-)", "P1PK/GLOB", "P P1 Pk",
                antibody="anti-PP1Pk", denominator=1_000_000),
    _definition(RarePhenotypeCode.AT_A_NEGATIVE, "At(a-)", "Augustine", "Ata",
                antibody="anti-Ata", denominator=100_000),
    _definition(RarePhenotypeCode.LAN_NEGATIVE, "Lan-", "LAN", "Lan",
                antibody="anti-Lan", denominator=20_000),
    _definition(RarePhenotypeCode.HY_NEGATIVE, "Hy-", "Dombrock", "Hy",
                antibody="anti-Hy", denominator=10_000),
    _definition(RarePhenotypeCode.JO_A_NEGATIVE, "Jo(a-)", "Dombrock", "Joa",
                antibody="anti-Joa", denominator=10_000),
    _definition(RarePhenotypeCode.VEL_NEGATIVE, "Vel-", "VEL", "Vel",
                antibody="anti-Vel", denominator=4_000),
    _definition(RarePhenotypeCode.JK_NULL, "Jk(a-b-)", "Kidd", "Jka Jkb",
                antibody="anti-Jk3", denominator=4_000),
    _definition(RarePhenotypeCode.LU_NULL, "Lu(a-b-)", "Lutheran", "Lua Lub",
                antibody="anti-Lu3", denominator=3_000),
)
_DEFINITIONS = {definition.code: definition for definition in RARE_PHENOTYPES}


def definition_for(code: RarePhenotypeCode) -> RarePhenotypeDefinition:
    return _DEFINITIONS[code]


def normalise_rare_antigens(names: tuple[str, ...]) -> tuple[str, ...]:
    """Validate an antigen profile, returned in reporting order."""
    cleaned = tuple(name.strip() for name in names)
    unknown = [name for name in cleaned if name not in RARE_ANTIGENS]
    if unknown:
        known = ", ".join(RARE_ANTIGEN_ORDER)
        reject(f"unknown rare antigen(s) {unknown}; expected from {known}",
               "unknown_rare_antigen")
    if len(set(cleaned)) != len(cleaned):
        reject("an antigen profile must not repeat an antigen",
               "duplicate_rare_antigen")
    return tuple(name for name in RARE_ANTIGEN_ORDER if name in cleaned)


def require_definition_antigens(code: RarePhenotypeCode,
                                negatives: tuple[str, ...]) -> tuple[str, ...]:
    """Normalise ``negatives``, refusing a claim missing its definition.

    A Jr(a-) registration typed only K-negative is not a Jr(a-)
    donor with extra typing; it is an unproven claim, refused here
    rather than searched as if the defining absence were tested.
    """
    ordered = normalise_rare_antigens(negatives)
    definition = definition_for(code)
    missing = [name for name in definition.negative_antigens if name not in ordered]
    if missing:
        reject(f"{definition.label} requires tested-negative {missing}",
               "missing_definition_antigens")
    return ordered


def matches_antigen_profile(negatives: tuple[str, ...],
                            required: tuple[str, ...]) -> bool:
    """True when every required antigen is typed negative in profile."""
    return set(normalise_rare_antigens(required)) <= set(negatives)


class RegistryStatus(ParseableEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class RareDonorRegistration:
    """One donor on the rare registry, with contact consent state.

    Consent is explicit and split: ``consent_contact`` allows recall
    for a matching patient, ``consent_international`` additionally
    allows the (de-identified) profile to be shared with other
    countries' rare-donor panels. Withdrawal clears both.
    """

    donor_id: str
    phenotype_code: RarePhenotypeCode
    negative_antigens: tuple[str, ...]
    country_code: str
    centre: str
    status: RegistryStatus
    consent_contact: bool
    consent_international: bool
    registered_on: date
    actor: str
    notes: str = ""

    @property
    def definition(self) -> RarePhenotypeDefinition:
        return definition_for(self.phenotype_code)

    @property
    def contactable(self) -> bool:
        return self.status is RegistryStatus.ACTIVE and self.consent_contact


def validate_country_code(text: str, field: str = "country_code") -> str:
    """Two-letter country code, upper-cased; anything else refused."""
    cleaned = text.strip().upper()
    if not _COUNTRY_CODE.fullmatch(cleaned):
        reject(f"{field} {text!r} is not a two-letter country code",
               f"bad_{field}")
    return cleaned


def validate_registration(entry: RareDonorRegistration, *,
                          today: date) -> RareDonorRegistration:
    """Normalise a registration, refusing unproven or unconsented claims."""
    negatives = require_definition_antigens(entry.phenotype_code,
                                            entry.negative_antigens)
    if entry.registered_on > today:
        reject(f"registered_on {entry.registered_on.isoformat()} is in the future",
               "future_registered_on")
    if entry.consent_international and not entry.consent_contact:
        reject("international sharing consent needs contact consent first",
               "international_without_contact_consent")
    if entry.status is RegistryStatus.ACTIVE and not entry.consent_contact:
        reject("an active registry entry needs contact consent",
               "active_without_contact_consent")
    if entry.status is RegistryStatus.WITHDRAWN and (
            entry.consent_contact or entry.consent_international):
        reject("a withdrawn registry entry cannot keep consent flags",
               "withdrawn_with_consent")
    return cleaned_record(
        entry, donor_id=require_identifier, centre=require_text,
        country_code=validate_country_code(entry.country_code),
        negative_antigens=negatives, actor=(require_text, "actor"))


def extra_negative_count(negatives: tuple[str, ...],
                         required: tuple[str, ...]) -> int:
    """Typed negatives beyond the requirement: search breadth rank."""
    return len(set(negatives) - set(normalise_rare_antigens(required)))
