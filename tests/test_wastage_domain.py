"""Wastage domain: taxonomy, exact rates, target bands, Pareto."""

from fractions import Fraction

from conftest import NOW as AT
from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.wastage import (
    DEFAULT_TARGETS,
    DEFAULT_UNIT_COST_MINOR,
    RateCell,
    ReasonCategory,
    TargetBand,
    WastageEvent,
    WastageReason,
    WastageTarget,
    assess_target,
    avoidable_share,
    cost_of_wastage,
    pareto,
    target_for,
    validate_wastage_event,
    vital_few,
    wastage_share,
)


def make_event(**overrides: object) -> WastageEvent:
    fields: dict[str, object] = {
        "event_id": "W-1", "unit_id": "U-1",
        "component_type": ComponentType.RED_CELLS,
        "blood_group": BloodGroup.O_NEG, "location_id": "FRIDGE-1",
        "reason": WastageReason.EXPIRED, "wasted_at": AT,
        "recorded_by": "tech-1", "volume_ml": 280, "unit_cost_minor": 15_000,
    }
    fields.update(overrides)
    return WastageEvent(**fields)  # type: ignore[arg-type]


def test_reason_taxonomy_categories_and_avoidability() -> None:
    assert WastageReason.EXPIRED.category is ReasonCategory.EXPIRY
    assert WastageReason.OUTDATED_STOCK.category is ReasonCategory.EXPIRY
    assert WastageReason.TEMPERATURE_EXCURSION.category is ReasonCategory.COLD_CHAIN
    assert WastageReason.BROKEN.category is ReasonCategory.HANDLING
    assert WastageReason.CLINICAL_DISCARD.category is ReasonCategory.CLINICAL
    assert WastageReason.REACTIVE_TEST.category is ReasonCategory.QUALITY
    assert WastageReason.LABELLING_ERROR.category is ReasonCategory.ADMINISTRATIVE
    unavoidable = {WastageReason.CLINICAL_DISCARD, WastageReason.REACTIVE_TEST,
                   WastageReason.QUALITY_FAILURE}
    assert {r for r in WastageReason if not r.avoidable} == unavoidable
    assert WastageReason.parse("temperature-excursion") is WastageReason.TEMPERATURE_EXCURSION
    refused("unknown_reason", lambda: WastageReason.parse("lost"))


def test_every_component_has_cost_and_target_defaults() -> None:
    assert set(DEFAULT_UNIT_COST_MINOR) == set(ComponentType)
    assert set(DEFAULT_TARGETS) == set(ComponentType)
    assert DEFAULT_UNIT_COST_MINOR[ComponentType.PLATELETS] == 35_000
    # Frozen components keep a year: tightest ceiling; platelets loosest.
    assert target_for(ComponentType.PLASMA).max_rate == Fraction(1, 50)
    assert target_for(ComponentType.PLATELETS).max_rate == Fraction(3, 25)
    assert target_for(ComponentType.RED_CELLS).warning_rate == Fraction(3, 100)


def test_validate_event_cleans_and_refuses_unexplained_other() -> None:
    cleaned = validate_wastage_event(make_event(notes="  swept  "))
    assert cleaned.notes == "swept" and cleaned.avoidable
    assert cleaned.category is ReasonCategory.EXPIRY
    refused("wastage_notes_required",
            lambda: validate_wastage_event(make_event(reason=WastageReason.OTHER)))
    explained = validate_wastage_event(
        make_event(reason=WastageReason.OTHER, notes="flood damage"))
    assert explained.notes == "flood damage"
    refused("volume_ml_out_of_range", lambda: validate_wastage_event(make_event(volume_ml=0)))
    refused("unit_cost_minor_out_of_range",
            lambda: validate_wastage_event(make_event(unit_cost_minor=-1)))
    refused("invalid_event_id", lambda: validate_wastage_event(make_event(event_id="W 1")))


def test_wastage_share_is_exact_resolved_fraction() -> None:
    assert wastage_share(wasted=3, issued=27) == Fraction(1, 10)
    assert wastage_share(wasted=0, issued=5) == Fraction(0)
    assert wastage_share(wasted=4, issued=0) == Fraction(1)
    assert wastage_share(wasted=0, issued=0) is None
    refused("bad_wasted", lambda: wastage_share(wasted=-1, issued=5))
    refused("bad_issued", lambda: wastage_share(wasted=1, issued=-5))


def test_rate_cell_rate_and_mean_cost_exact() -> None:
    cell = RateCell("component", "platelets", wasted=6, issued=42, cost_minor=210_001)
    assert cell.resolved == 48
    assert cell.rate == Fraction(1, 8)
    assert cell.mean_cost_minor == Fraction(210_001, 6)
    empty = RateCell("site", "FRIDGE-9", wasted=0, issued=0)
    assert empty.rate is None and empty.mean_cost_minor is None


def test_target_bands_at_exact_edges() -> None:
    target = target_for(ComponentType.RED_CELLS)  # warn 3/100, max 1/20
    assert assess_target(Fraction(3, 100), target).band is TargetBand.WITHIN
    assert assess_target(Fraction(1, 25), target).band is TargetBand.WARNING
    assert assess_target(Fraction(1, 20), target).band is TargetBand.WARNING
    assert assess_target(Fraction(0), target).component_type is ComponentType.RED_CELLS
    breach = assess_target(Fraction(3, 50), target)
    assert breach.band is TargetBand.BREACH and breach.breached
    assert breach.excess == Fraction(1, 100)
    no_data = assess_target(None, target)
    assert no_data.band is TargetBand.NO_DATA and no_data.excess is None
    refused("bad_wastage_rate", lambda: assess_target(Fraction(3, 2), target))


def test_target_validation_refuses_inverted_or_out_of_range() -> None:
    refused("warning_not_below_maximum",
            lambda: WastageTarget(ComponentType.PLASMA, Fraction(1, 10), Fraction(1, 10)))
    refused("bad_max_rate",
            lambda: WastageTarget(ComponentType.PLASMA, Fraction(0), Fraction(3, 2)))


COUNTS = {WastageReason.EXPIRED: (10, 150_000), WastageReason.BROKEN: (5, 75_000),
          WastageReason.CLINICAL_DISCARD: (3, 45_000),
          WastageReason.TEMPERATURE_EXCURSION: (2, 30_000),
          WastageReason.REACTIVE_TEST: (0, 0)}


def test_pareto_exact_shares_cumulative_and_cost() -> None:
    rows = pareto(COUNTS)
    assert [row.reason for row in rows] == [
        WastageReason.EXPIRED, WastageReason.BROKEN,
        WastageReason.CLINICAL_DISCARD, WastageReason.TEMPERATURE_EXCURSION]
    assert [row.share for row in rows] == [Fraction(1, 2), Fraction(1, 4),
                                           Fraction(3, 20), Fraction(1, 10)]
    assert [row.cumulative_share for row in rows] == [
        Fraction(1, 2), Fraction(3, 4), Fraction(9, 10), Fraction(1)]
    assert rows[0].cost_share == Fraction(1, 2)
    assert rows[0].reason.avoidable and not rows[2].reason.avoidable
    assert sum(row.share for row in rows) == 1


def test_pareto_ties_break_by_reason_and_empty_ranks_nothing() -> None:
    tied = pareto({WastageReason.BROKEN: (2, 0), WastageReason.EXPIRED: (2, 0)})
    assert [row.reason.value for row in tied] == ["broken", "expired"]
    assert tied[0].cost_share is None  # zero total cost, not a fake share
    assert pareto({}) == ()
    assert pareto({WastageReason.EXPIRED: (0, 0)}) == ()
    refused("bad_expired_units", lambda: pareto({WastageReason.EXPIRED: (-1, 0)}))


def test_vital_few_and_avoidable_share_exact() -> None:
    rows = pareto(COUNTS)
    assert [row.reason for row in vital_few(rows)] == [
        WastageReason.EXPIRED, WastageReason.BROKEN,
        WastageReason.CLINICAL_DISCARD]  # cumulative 9/10 first reaches 4/5
    assert [row.reason for row in vital_few(rows, Fraction(1, 2))] == [
        WastageReason.EXPIRED]
    assert vital_few(()) == ()
    refused("bad_vital_share", lambda: vital_few(rows, Fraction(0)))
    # Avoidable: expired 10 + broken 5 + excursion 2 of 20 wasted.
    assert avoidable_share(COUNTS) == Fraction(17, 20)
    assert avoidable_share({}) is None


def test_cost_of_wastage_sums_minor_units_exactly() -> None:
    events = (make_event(), make_event(event_id="W-2", unit_cost_minor=35_000))
    assert cost_of_wastage(events) == 50_000
    assert cost_of_wastage(()) == 0
