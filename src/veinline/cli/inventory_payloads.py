"""JSON payloads and text lines for inventory commands.

Payloads are ``render_values`` over the dataclass fields, so a new
field cannot silently go missing from the JSON output.
"""

from __future__ import annotations

from veinline.inventory_rows import Movement
from veinline.locations import StorageLocation
from veinline.placement import StockUnit
from veinline.records import render_values
from veinline.stock import StockAssessment
from veinline.stock_store import StockCellCounts
from veinline.target_store import StockTarget
from veinline.temperature import Excursion, TemperatureReading


def location_payload(location: StorageLocation) -> dict[str, object]:
    return render_values(location)


def location_line(location: StorageLocation) -> str:
    return (
        f"{location.location_id}\t{location.kind.value}\t{location.status.value}"
        f"\t{location.temp_min_celsius}..{location.temp_max_celsius} C"
        f"\tcapacity {location.capacity_units}\t{location.name}"
    )


def unit_payload(unit: StockUnit) -> dict[str, object]:
    return render_values(unit)


def unit_line(unit: StockUnit) -> str:
    return (
        f"{unit.unit_id}\t{unit.component_type.value}\t{unit.blood_group.value}"
        f"\t{unit.status.value}\texpires {unit.expires_at.isoformat()}"
        f"\t{unit.location_id or 'unplaced'}"
    )


def movement_payload(movement: Movement) -> dict[str, object]:
    return render_values(movement)


def movement_line(movement: Movement) -> str:
    return (
        f"{movement.moved_at.isoformat()}\t{movement.unit_id}"
        f"\t{movement.from_location_id or 'unplaced'} -> {movement.to_location_id}"
        f"\t{movement.actor}\t{movement.reason}"
    )


def reading_payload(reading: TemperatureReading) -> dict[str, object]:
    return render_values(reading)


def excursion_payload(excursion: Excursion) -> dict[str, object]:
    return render_values(excursion, duration_seconds=excursion.duration_seconds)


def excursion_line(excursion: Excursion) -> str:
    return (
        f"{excursion.started_at.isoformat()}..{excursion.ended_at.isoformat()}"
        f"\t{excursion.direction}\t{excursion.reading_count} reading(s)"
        f"\tworst deviation {excursion.max_deviation_celsius} C"
    )


def stock_cell_payload(cell: StockCellCounts) -> dict[str, object]:
    return render_values(cell)


def target_payload(target: StockTarget) -> dict[str, object]:
    return render_values(target)


def assessment_payload(assessment: StockAssessment) -> dict[str, object]:
    return render_values(
        assessment,
        status=assessment.status,
        has_shortage=assessment.has_shortage,
        total_shortage=assessment.total_shortage,
        total_surplus=assessment.total_surplus,
    )


def assessment_lines(assessment: StockAssessment) -> list[str]:
    lines = [
        f"{cell.component_type.value}\t{cell.blood_group.value}"
        f"\tavailable {cell.available}\ttarget {cell.target}"
        f"\tshortage {cell.shortage}\tsurplus {cell.surplus}"
        for cell in assessment.cells
    ]
    lines.append(
        f"status {assessment.status}: shortage {assessment.total_shortage}, "
        f"surplus {assessment.total_surplus}"
    )
    return lines
