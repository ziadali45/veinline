"""HLA platelet domain: typing, antibody specificities, exact PRA."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import refused
from veinline.hla_platelets import (
    AntibodyPanel,
    CciEpisode,
    CciTiming,
    CrossmatchResult,
    PlateletHlaTyping,
    PlateletMatchGrade,
    RefractorinessStatus,
    Sensitisation,
    antigen_of,
    assess_refractoriness,
    check_specificities_not_self,
    grade_donor,
    parse_platelet_typing,
    parse_specificities,
    select_donors,
    validate_antibody_panel,
    validate_cci_episode,
    validate_platelet_typing,
)

AT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def panel(**changes: object) -> AntibodyPanel:
    values: dict[str, object] = {
        "panel_id": "AB-1", "patient_ref": "P-1", "specificities": ("B44", "A2"),
        "panel_reactive": 45, "panel_total": 90, "tested_at": AT,
    }
    values.update(changes)
    return AntibodyPanel(**values)  # type: ignore[arg-type]


def test_typing_canonicalises_sorts_and_derives_antigens() -> None:
    typing = parse_platelet_typing("03:01,A*02:01", "B*44:02,07:02")
    assert typing.a == ("A*02:01", "A*03:01")
    assert typing.b == ("B*07:02", "B*44:02")
    assert typing.antigens == ("A2", "A3", "B7", "B44")
    assert typing.describe() == "A A*02:01/A*03:01 B B*07:02/B*44:02"
    assert antigen_of("B*15:01") == "B15"


def test_homozygous_typing_expresses_one_antigen_at_that_locus() -> None:
    typing = validate_platelet_typing(PlateletHlaTyping(
        a=("A*02:01", "A*02:05"), b=("B*44:02", "B*44:03")))
    assert typing.antigens == ("A2", "B44")


def test_off_panel_and_wrong_locus_alleles_are_refused() -> None:
    refused("unknown_hla_allele", lambda: parse_platelet_typing("99:01,02:01", "07:02,44:02"))
    refused("hla_locus_mismatch", lambda: parse_platelet_typing("B*07:02,02:01", "07:02,44:02"))
    refused("malformed_hla_typing", lambda: parse_platelet_typing("02:01", "07:02,44:02"))


def test_specificities_parse_sorted_and_refuse_unknown_or_repeated() -> None:
    assert parse_specificities("b44, A2") == ("A2", "B44")
    assert parse_specificities("") == ()
    refused("unknown_hla_specificity", lambda: parse_specificities("A99"))
    refused("unknown_hla_specificity", lambda: parse_specificities("DR4"))
    refused("duplicate_hla_specificity", lambda: parse_specificities("A2,A2"))


def test_pra_is_exact_and_sensitisation_boundaries_hold() -> None:
    checked = validate_antibody_panel(panel())
    assert checked.specificities == ("A2", "B44")
    assert checked.pra_percent == Fraction(50)
    assert checked.sensitisation is Sensitisation.SENSITISED
    third = validate_antibody_panel(panel(panel_reactive=1, panel_total=3))
    assert third.pra_percent == Fraction(100, 3)
    boundary = validate_antibody_panel(panel(panel_reactive=72, panel_total=90))
    assert boundary.pra_percent == Fraction(80)
    assert boundary.sensitisation is Sensitisation.HIGHLY_SENSITISED
    below = validate_antibody_panel(panel(panel_reactive=71, panel_total=90))
    assert below.sensitisation is Sensitisation.SENSITISED
    clear = validate_antibody_panel(panel(specificities=(), panel_reactive=0))
    assert clear.pra_percent == Fraction(0)
    assert clear.sensitisation is Sensitisation.UNSENSITISED


def test_inconsistent_panels_are_refused() -> None:
    refused("implausible_panel_total", lambda: validate_antibody_panel(panel(panel_total=0)))
    refused("implausible_panel_reactive",
            lambda: validate_antibody_panel(panel(panel_reactive=91)))
    refused("specificity_without_reactivity",
            lambda: validate_antibody_panel(panel(panel_reactive=0)))
    refused("reactivity_without_specificity",
            lambda: validate_antibody_panel(panel(specificities=())))


def test_antibody_against_own_antigen_is_refused() -> None:
    typing = parse_platelet_typing("02:01,03:01", "07:02,44:02")
    refused("antibody_against_self",
            lambda: check_specificities_not_self(typing, validate_antibody_panel(panel())))
    other = validate_antibody_panel(panel(specificities=("A11", "B35")))
    check_specificities_not_self(typing, other)


def episode(episode_id: str, *, timing: CciTiming | None = None, pre: int = 10, post: int = 30,
            at: datetime = AT, bsa: Fraction = Fraction(9, 5),
            dose: Fraction = Fraction(3)) -> CciEpisode:

    return CciEpisode(episode_id, "P-1", at, timing or CciTiming.ONE_HOUR,
                      Fraction(pre), Fraction(post), bsa, dose)


def test_cci_is_exact_fraction_from_counts_bsa_and_dose() -> None:
    # Increment 20 x10^9/L, BSA 1.8 m2, dose 3 x10^11: 20*1000*1.8/3.
    checked = validate_cci_episode(episode("CCI-1"))
    assert checked.increment == Fraction(20)
    assert checked.cci == Fraction(12000)
    assert not checked.poor
    # A third-of-a-unit dose keeps the fraction exact, never 11999.99.
    odd = validate_cci_episode(episode("CCI-2", dose=Fraction(10, 3)))
    assert odd.cci == Fraction(10800)


def test_cci_thresholds_differ_by_timing_and_boundary_passes() -> None:

    # CCI exactly 7500 at one hour is adequate; one count less is poor.
    boundary = episode("CCI-1", pre=10, post=35, bsa=Fraction(3, 2), dose=Fraction(5))
    assert boundary.cci == Fraction(7500)
    assert not boundary.poor
    below = episode("CCI-2", pre=10, post=34, bsa=Fraction(3, 2), dose=Fraction(5))
    assert below.cci == Fraction(7200)
    assert below.poor
    # The same 7200 at 24 hours clears the lower survival threshold.
    survival = episode("CCI-3", timing=CciTiming.TWENTY_FOUR_HOUR, pre=10, post=34,
                       bsa=Fraction(3, 2), dose=Fraction(5))
    assert not survival.poor
    fallen = episode("CCI-4", timing=CciTiming.TWENTY_FOUR_HOUR, pre=30, post=20)
    assert fallen.cci == Fraction(-6000)
    assert fallen.poor


def test_implausible_cci_inputs_are_refused() -> None:
    refused("implausible_platelet_count",
            lambda: validate_cci_episode(episode("CCI-1", pre=-1)))
    refused("implausible_bsa", lambda: validate_cci_episode(episode("CCI-1", bsa=Fraction(4))))
    refused("implausible_platelet_dose",
            lambda: validate_cci_episode(episode("CCI-1", dose=Fraction(0))))


def test_refractoriness_needs_two_consecutive_poor_one_hour_ccis() -> None:

    poor = {"pre": 10, "post": 15}  # CCI 3000 at the default BSA/dose
    first = episode("CCI-1", at=AT, **poor)  # type: ignore[arg-type]
    second = episode("CCI-2", at=AT + timedelta(days=1), **poor)  # type: ignore[arg-type]
    single = assess_refractoriness((first,))
    assert single.status is RefractorinessStatus.POOR_RESPONSE
    assert single.reason_codes == ("poor_one_hour_cci",)
    assert not single.refractory
    both = assess_refractoriness((second, first))  # order is derived, not trusted
    assert both.status is RefractorinessStatus.REFRACTORY
    assert both.refractory
    assert both.consecutive_poor_one_hour == 2
    assert both.latest_episode_id == "CCI-2"
    assert both.latest_cci == Fraction(3000)
    # An adequate one-hour recovery breaks the streak.
    recovered = episode("CCI-3", at=AT + timedelta(days=2))
    after = assess_refractoriness((first, second, recovered))
    assert after.status is RefractorinessStatus.ADEQUATE
    assert after.consecutive_poor_one_hour == 0
    assert after.poor_one_hour == 2
    # Poor 24-hour survival alone is consumption to investigate.
    survival = episode("CCI-4", timing=CciTiming.TWENTY_FOUR_HOUR, **poor)  # type: ignore[arg-type]
    judged = assess_refractoriness((survival,))
    assert judged.status is RefractorinessStatus.POOR_RESPONSE
    assert judged.reason_codes == ("poor_twenty_four_hour_cci",)
    assert judged.poor_twenty_four_hour == 1


def test_no_episodes_is_its_own_status() -> None:

    empty = assess_refractoriness(())
    assert empty.status is RefractorinessStatus.NO_EPISODES
    assert empty.latest_cci is None
    assert empty.reason_codes == ("no_cci_episodes",)


PATIENT = parse_platelet_typing("02:01,03:01", "07:02,44:02")  # A2 A3 B7 B44


def donor(a: str, b: str) -> PlateletHlaTyping:
    return parse_platelet_typing(a, b)


def test_match_grades_count_mismatched_antigens() -> None:
    exact = grade_donor(PATIENT, donor("02:05,03:01", "44:03,07:02"), donor_id="D-1")
    assert exact.grade is PlateletMatchGrade.A  # allele differs, antigen matches
    assert exact.mismatch_count == 0
    # A11 is cross-reactive with the patient's A3 (A1 group): BU.
    bu = grade_donor(PATIENT, donor("02:01,11:01", "07:02,44:02"), donor_id="D-2")
    assert bu.grade is PlateletMatchGrade.BU
    assert bu.mismatched_antigens == ("A11",)
    assert bu.cross_reactive_antigens == ("A11",)
    # A26 shares no group with A2/A3/B7/B44: BX.
    bx = grade_donor(PATIENT, donor("02:01,26:01", "07:02,44:02"), donor_id="D-3")
    assert bx.grade is PlateletMatchGrade.BX
    assert bx.cross_reactive_antigens == ()
    c_grade = grade_donor(PATIENT, donor("11:01,26:01", "07:02,44:02"), donor_id="D-4")
    assert c_grade.grade is PlateletMatchGrade.C
    assert c_grade.mismatch_count == 2
    d_grade = grade_donor(PATIENT, donor("11:01,26:01", "35:01,44:02"), donor_id="D-5")
    assert d_grade.grade is PlateletMatchGrade.D
    assert d_grade.mismatched_antigens == ("A11", "A26", "B35")
    four = grade_donor(PATIENT, donor("11:01,26:01", "35:01,51:01"), donor_id="D-6")
    assert four.grade is PlateletMatchGrade.D
    assert four.mismatch_count == 4


def test_homozygous_mismatch_counts_one_antigen() -> None:
    judged = grade_donor(PATIENT, donor("11:01,11:01", "07:02,44:02"), donor_id="D-1")
    assert judged.mismatched_antigens == ("A11",)
    assert judged.grade is PlateletMatchGrade.BU


def test_antibody_conflict_excludes_even_a_good_grade() -> None:
    judged = grade_donor(PATIENT, donor("02:01,11:01", "07:02,44:02"), donor_id="D-1",
                         specificities=("A11",))
    assert judged.grade is PlateletMatchGrade.BU
    assert judged.antibody_conflicts == ("A11",)
    assert not judged.antigen_negative
    assert not judged.selectable
    assert judged.reason_codes == ("antibody_targeted_antigen",)


def test_selection_ranks_grade_then_crossmatch_and_reports_excluded() -> None:
    pool = (
        ("D-BX", donor("02:01,26:01", "07:02,44:02")),
        ("D-BU-UNTESTED", donor("02:01,11:01", "07:02,44:02")),
        ("D-BU-XM", donor("03:01,01:01", "07:02,44:02")),  # A1, cross-reactive
        ("D-A", donor("02:01,03:01", "07:02,44:02")),
        ("D-TARGETED", donor("02:01,32:01", "07:02,44:02")),
        ("D-XM-BAD", donor("02:01,03:01", "07:02,35:01")),
    )
    selection = select_donors(
        PATIENT, pool, specificities=("A32",),
        crossmatch={"D-BU-XM": CrossmatchResult.COMPATIBLE,
                    "D-XM-BAD": CrossmatchResult.INCOMPATIBLE})
    assert [match.donor_id for match in selection.ranked] == [
        "D-A", "D-BU-XM", "D-BU-UNTESTED", "D-BX"]
    assert selection.best is not None and selection.best.donor_id == "D-A"
    assert selection.has_match
    excluded = {match.donor_id: match.reason_codes for match in selection.excluded}
    assert excluded == {"D-TARGETED": ("antibody_targeted_antigen",),
                        "D-XM-BAD": ("crossmatch_incompatible",)}
    empty = select_donors(PATIENT, pool[4:], specificities=("A32",),
                          crossmatch={"D-XM-BAD": CrossmatchResult.INCOMPATIBLE})
    assert not empty.has_match
    assert empty.best is None
