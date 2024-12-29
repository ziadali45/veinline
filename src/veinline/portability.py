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
from pathlib import Path
from typing import TypeVar

from veinline.backup import atomic_write_owner_only
from veinline.errors import StorageError
from veinline.failures import block, reject
from veinline.hospital_store import HospitalStore
from veinline.location_store import LocationStore
from veinline.records import render_values
from veinline.store import Store, require_actor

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
