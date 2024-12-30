"""Data export and import as JSON lines.

The portable entity set is deliberately bounded to the registries a
service re-creates when it moves systems: donors, hospitals, and
storage locations. Transactional history (donations, units, orders,
issues) is not portable this way — it belongs in a whole-database
backup (``veinline.backup``), where foreign keys and audit rows stay
consistent, rather than being replayed record by record into a
database that may already hold half of it.

Each line is one record: ``{"schema": "veinline-export/1",
"entity": "donor", "record": {...}}``. Export files are owner-only
(0600) because donor records are health data. Import validates
every line strictly through the domain validators, refuses duplicate
identifiers both inside the file and against the database, and
inserts all-or-nothing in one transaction; ``dry_run`` reports the
would-insert counts without writing.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import NoReturn, TypeVar

from veinline.backup import atomic_write_owner_only
from veinline.blood import BloodGroup
from veinline.donors import Donor, Sex, validate_donor
from veinline.errors import StorageError, VeinlineError
from veinline.failures import block, reject
from veinline.hospital_store import HospitalStore
from veinline.location_store import LocationStore
from veinline.locations import LocationKind, LocationStatus, StorageLocation, validate_location
from veinline.orders import Hospital, HospitalStatus, validate_hospital
from veinline.records import render_values
from veinline.repository import insert_record
from veinline.store import Store, require_actor
from veinline.validation import ParseableEnum

EXPORT_SCHEMA = "veinline-export/1"
ENTITIES: tuple[str, ...] = ("donor", "hospital", "location")
_PAGE_SIZE = 1000

RecordT = TypeVar("RecordT")


@dataclass(frozen=True)
class ExportReport:
    path: str
    counts: dict[str, int] = field(default_factory=dict)
    total: int = 0


def _checked_entities(entities: Iterable[str]) -> tuple[str, ...]:
    requested = tuple(entities)
    if not requested:
        reject("no entities selected for export", "no_entities_selected")
    for entity in requested:
        if entity not in ENTITIES:
            reject(f"unknown entity {entity!r}; expected one of {', '.join(ENTITIES)}",
                   "unknown_entity")
    if len(set(requested)) != len(requested):
        reject("each entity may be selected only once", "duplicate_entity")
    return tuple(entity for entity in ENTITIES if entity in requested)


def _all_pages(fetch: Callable[[int, int], Sequence[RecordT]]) -> list[RecordT]:
    records: list[RecordT] = []
    while True:
        page = fetch(_PAGE_SIZE, len(records))
        records.extend(page)
        if len(page) < _PAGE_SIZE:
            return records


def _export_records(store: Store, entity: str) -> list[object]:
    if entity == "donor":
        return list(_all_pages(lambda limit, offset: store.list_donors(limit=limit,
                                                                         offset=offset)))
    if entity == "hospital":
        hospitals = HospitalStore(store)
        return list(_all_pages(lambda limit, offset: hospitals.list_hospitals(
            limit=limit, offset=offset)))
    locations = LocationStore(store)
    return list(_all_pages(lambda limit, offset: locations.list_locations(
        limit=limit, offset=offset)))


def export_data(
    store: Store, target: Path, *, actor: str, entities: Iterable[str] = ENTITIES,
    force: bool = False,
) -> ExportReport:
    """Export the selected registries to ``target`` as JSON lines."""
    exporter = require_actor(actor)
    selected = _checked_entities(entities)
    if target.resolve() == store.path.resolve():
        block("export target is the live database", "export_target_is_source")
    if target.exists() and not force:
        block(f"export {target} already exists; pass --force to replace it", "export_exists")
    lines: list[str] = []
    counts: dict[str, int] = {}
    for entity in selected:
        records = _export_records(store, entity)
        counts[entity] = len(records)
        for record in records:
            lines.append(json.dumps(
                {"schema": EXPORT_SCHEMA, "entity": entity, "record": render_values(record)},
                sort_keys=True))
    content = ("\n".join(lines) + "\n" if lines else "").encode()
    try:
        atomic_write_owner_only(target, content)
    except OSError as exc:
        raise StorageError(f"cannot write export {target}: {exc}", code="export_failed") from exc
    detail = ", ".join(f"{entity}={counts[entity]}" for entity in selected)
    with store.transaction():
        store.audit(exporter, "data.export", "export", target.name, detail)
    return ExportReport(path=str(target), counts=counts, total=sum(counts.values()))


@dataclass(frozen=True)
class ImportReport:
    path: str
    counts: dict[str, int] = field(default_factory=dict)
    total: int = 0
    dry_run: bool = False


def _invalid(line_number: int, message: str) -> NoReturn:
    reject(f"line {line_number}: {message}", "import_invalid")


def _exact_keys(record: dict[str, object], expected: set[str], line_number: int) -> None:
    if set(record) != expected:
        missing = sorted(expected - set(record))
        unknown = sorted(set(record) - expected)
        _invalid(line_number, f"record fields mismatch (missing {missing}, unknown {unknown})")


def _field(record: dict[str, object], name: str, line_number: int) -> object:
    if name not in record:
        _invalid(line_number, f"missing field {name}")
    return record[name]


def _text_field(record: dict[str, object], name: str, line_number: int) -> str:
    value = _field(record, name, line_number)
    if not isinstance(value, str):
        _invalid(line_number, f"field {name} must be a string")
    return value


def _bool_field(record: dict[str, object], name: str, line_number: int) -> bool:
    value = _field(record, name, line_number)
    if not isinstance(value, bool):
        _invalid(line_number, f"field {name} must be a boolean")
    return value


def _int_field(record: dict[str, object], name: str, line_number: int) -> int:
    value = _field(record, name, line_number)
    if not isinstance(value, int) or isinstance(value, bool):
        _invalid(line_number, f"field {name} must be an integer")
    return value


def _number_field(record: dict[str, object], name: str, line_number: int) -> float:
    value = _field(record, name, line_number)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        _invalid(line_number, f"field {name} must be a number")
    return float(value)


def _optional_number_field(
    record: dict[str, object], name: str, line_number: int
) -> float | None:
    return None if _field(record, name, line_number) is None else _number_field(
        record, name, line_number)


def _date_field(record: dict[str, object], name: str, line_number: int) -> date:
    text = _text_field(record, name, line_number)
    try:
        return date.fromisoformat(text)
    except ValueError:
        _invalid(line_number, f"field {name} is not an ISO date: {text!r}")


def _optional_date_field(record: dict[str, object], name: str, line_number: int) -> date | None:
    if _field(record, name, line_number) is None:
        return None
    return _date_field(record, name, line_number)


EnumT = TypeVar("EnumT", bound=ParseableEnum)


def _enum_field(
    record: dict[str, object], name: str, enum_type: type[EnumT], line_number: int
) -> EnumT:
    return enum_type.parse(_text_field(record, name, line_number))


def _donor_from(record: dict[str, object], line_number: int, today: date) -> Donor:
    _exact_keys(record, {"donor_id", "full_name", "blood_group", "date_of_birth", "sex",
                         "weight_kg", "contact", "deferred_until", "deferral_reason",
                         "permanently_deferred"}, line_number)
    donor = Donor(
        donor_id=_text_field(record, "donor_id", line_number).strip(),
        full_name=_text_field(record, "full_name", line_number).strip(),
        blood_group=_enum_field(record, "blood_group", BloodGroup, line_number),
        date_of_birth=_date_field(record, "date_of_birth", line_number),
        sex=_enum_field(record, "sex", Sex, line_number),
        weight_kg=_optional_number_field(record, "weight_kg", line_number),
        contact=_text_field(record, "contact", line_number),
        deferred_until=_optional_date_field(record, "deferred_until", line_number),
        deferral_reason=_text_field(record, "deferral_reason", line_number),
        permanently_deferred=_bool_field(record, "permanently_deferred", line_number))
    validate_donor(donor, today=today)
    return donor


def _hospital_from(record: dict[str, object], line_number: int) -> Hospital:
    _exact_keys(record, {"hospital_id", "name", "status", "contact", "notes"}, line_number)
    return validate_hospital(Hospital(
        hospital_id=_text_field(record, "hospital_id", line_number),
        name=_text_field(record, "name", line_number),
        status=_enum_field(record, "status", HospitalStatus, line_number),
        contact=_text_field(record, "contact", line_number),
        notes=_text_field(record, "notes", line_number)))


def _location_from(record: dict[str, object], line_number: int) -> StorageLocation:
    _exact_keys(record, {"location_id", "name", "kind", "temp_min_celsius", "temp_max_celsius",
                         "capacity_units", "status", "notes"}, line_number)
    return validate_location(StorageLocation(
        location_id=_text_field(record, "location_id", line_number),
        name=_text_field(record, "name", line_number),
        kind=_enum_field(record, "kind", LocationKind, line_number),
        temp_min_celsius=_number_field(record, "temp_min_celsius", line_number),
        temp_max_celsius=_number_field(record, "temp_max_celsius", line_number),
        capacity_units=_int_field(record, "capacity_units", line_number),
        status=_enum_field(record, "status", LocationStatus, line_number),
        notes=_text_field(record, "notes", line_number)))


# Entity -> (table, identifier column); identifiers are checked for
# duplicates against the file itself and against these tables.
_ENTITY_TABLES = {"donor": ("donors", "donor_id"), "hospital": ("hospitals", "hospital_id"),
                  "location": ("storage_locations", "location_id")}


def _record_id(record: Donor | Hospital | StorageLocation) -> str:
    if isinstance(record, Donor):
        return record.donor_id
    if isinstance(record, Hospital):
        return record.hospital_id
    return record.location_id


def _build_record(
    entity: str, record_data: dict[str, object], line_number: int, today: date
) -> Donor | Hospital | StorageLocation:
    try:
        if entity == "donor":
            return _donor_from(record_data, line_number, today)
        if entity == "hospital":
            return _hospital_from(record_data, line_number)
        return _location_from(record_data, line_number)
    except VeinlineError as exc:
        if exc.code == "import_invalid":
            raise
        _invalid(line_number, exc.message)


def _parse_import(
    source: Path, today: date
) -> list[tuple[str, Donor | Hospital | StorageLocation]]:
    if not source.is_file():
        raise StorageError(f"import file {source} does not exist", code="import_not_found")
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        reject(f"import file is not readable UTF-8: {exc}", "import_invalid")
    parsed: list[tuple[str, Donor | Hospital | StorageLocation]] = []
    seen: set[tuple[str, str]] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            _invalid(line_number, "blank line")
        try:
            entry: object = json.loads(line)
        except ValueError as exc:
            _invalid(line_number, f"not valid JSON: {exc}")
        if not isinstance(entry, dict) or set(entry) != {"schema", "entity", "record"}:
            _invalid(line_number, "entry must carry exactly schema, entity, and record")
        if entry["schema"] != EXPORT_SCHEMA:
            _invalid(line_number, f"unknown schema {entry['schema']!r}")
        entity = entry["entity"]
        if entity not in ENTITIES or not isinstance(entry["record"], dict):
            _invalid(line_number, f"unknown entity {entity!r} or record is not an object")
        record_data: dict[str, object] = entry["record"]
        record = _build_record(entity, record_data, line_number, today)
        identifier = _record_id(record)
        if (entity, identifier) in seen:
            block(f"line {line_number}: duplicate {entity} {identifier} in import file",
                  "import_duplicate")
        seen.add((entity, identifier))
        parsed.append((entity, record))
    if not parsed:
        reject("import file contains no records", "import_invalid")
    return parsed


def import_data(
    store: Store, source: Path, *, actor: str, dry_run: bool = False, today: date | None = None,
) -> ImportReport:
    """Import an export file all-or-nothing, or report a dry run.

    Every record is validated and duplicate-checked before anything
    is written, so a refused import leaves the database exactly as
    it was. Statuses are preserved as exported (a suspended hospital
    imports suspended); each insert is audited as an import.
    """
    importer = require_actor(actor)
    parsed = _parse_import(source, today or date.today())
    counts = dict.fromkeys(ENTITIES, 0)
    for entity, record in parsed:
        table, key = _ENTITY_TABLES[entity]
        identifier = _record_id(record)
        if store.exists(f"SELECT 1 FROM {table} WHERE {key} = ?", (identifier,)):
            block(f"{entity} {identifier} already exists", "import_duplicate")
        counts[entity] += 1
    if dry_run:
        return ImportReport(path=str(source), counts=counts, total=len(parsed), dry_run=True)
    with store.transaction():
        for _entity, record in parsed:
            if isinstance(record, Donor):
                store.add_donor(record, actor=importer, today=today or date.today())
            elif isinstance(record, Hospital):
                insert_record(store, "hospitals", record)
                store.audit(importer, "hospital.create", "hospital", record.hospital_id,
                            f"{record.name} (imported, {record.status.value})")
            else:
                insert_record(store, "storage_locations", record)
                store.audit(importer, "inventory.location_add", "storage_location",
                            record.location_id, f"{record.kind.value} (imported)")
        detail = ", ".join(f"{entity}={counts[entity]}" for entity in ENTITIES)
        store.audit(importer, "data.import", "import", source.name, detail)
    return ImportReport(path=str(source), counts=counts, total=len(parsed))
