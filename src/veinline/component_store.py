"""Component preparation repository: every mutation, audited, atomic.

Unit IDs are generated deterministically and never operator-chosen:
derived units are ``<donation>-RC1`` / ``-PLS1`` / ``-PLT1`` by type
and index, split children ``<parent>-S1``, cryoprecipitate
``<plasma>-CRY1``, and a pool ``POOL-<hash of parent ids>``. A
collision therefore means the material was already processed.

"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta

from veinline.blood import BloodGroup, ComponentType
from veinline.component_records import (
    UNIT_COLUMNS,
    ComponentRepository,
    donation_not_found,
    unit_not_found,
)
from veinline.components import ComponentStatus, ComponentUnit, Units, initial_expiry
from veinline.donations import DonationStatus, DonationType
from veinline.failures import block
from veinline.preparation import (
    CRYO_DEFAULT_VOLUME_ML,
    Yields,
    plan_cryoprecipitate,
    plan_derivation,
    plan_pool,
    plan_split,
)
from veinline.records import from_row
from veinline.timeutil import stored_datetime

MAX_PREPARATION_DELAY_HOURS = 24
POOL_ID_HASH_LENGTH = 10

_ID_CODES: dict[ComponentType, str] = {
    ComponentType.WHOLE_BLOOD: "WB",
    ComponentType.RED_CELLS: "RC",
    ComponentType.PLASMA: "PLS",
    ComponentType.PLATELETS: "PLT",
    ComponentType.CRYOPRECIPITATE: "CRY",
}


class ComponentStore(ComponentRepository):
    """Preparation writes against one Veinline database."""

    def get_unit(self, unit_id: str) -> ComponentUnit:
        return self._fetch(unit_id)

    def derive_components(
        self, donation_id: str, yields: Yields, *, actor: str, at: datetime
    ) -> Units:
        with self._write(actor, at) as who:
            row = self._store.query_one(
                "SELECT donation_type, status, blood_group, collected_at, volume_ml"
                " FROM donations WHERE donation_id = ?",
                (donation_id,),
            )
            if row is None:
                donation_not_found(donation_id)
            status = DonationStatus.parse(str(row["status"]))
            if status is DonationStatus.DISCARDED:
                block(f"donation {donation_id} is discarded", "donation_discarded")
            if self._store.exists(
                "SELECT 1 FROM component_units WHERE donation_id = ?", (donation_id,)
            ):
                block(f"donation {donation_id} already processed", "donation_already_processed")
            collected_at = stored_datetime(str(row["collected_at"]))
            if at < collected_at:
                block("preparation before collection", "processing_before_collection")
            if at > collected_at + timedelta(hours=MAX_PREPARATION_DELAY_HOURS):
                block("preparation over 24h after collection", "preparation_window_missed")
            plan = plan_derivation(
                DonationType.parse(str(row["donation_type"])),
                int(row["volume_ml"]),
                BloodGroup.parse(str(row["blood_group"])),
                yields,
            )
            units = self._insert_derived(
                donation_id,
                plan.yields,
                group=plan.blood_group,
                collected_at=collected_at,
                at=at,
                auditor=who,
            )
            detail = ",".join(unit.unit_id for unit in units)
            self._store.audit(who, "donation.processed", "donation", donation_id, detail)
            return units

    def _insert_derived(
        self,
        donation_id: str,
        yields: Yields,
        *,
        group: BloodGroup,
        collected_at: datetime,
        at: datetime,
        auditor: str,
    ) -> Units:
        seen: Counter[ComponentType] = Counter()
        units: list[ComponentUnit] = []
        for item in yields:
            seen[item.component_type] += 1
            code = _ID_CODES[item.component_type]
            unit_id = self._checked_id(f"{donation_id}-{code}{seen[item.component_type]}")
            # Positional fields mirror the component_units column order.
            unit = ComponentUnit(
                unit_id,
                donation_id,
                None,
                item.component_type,
                group,
                ComponentStatus.QUARANTINED,
                item.volume_ml,
                collected_at,
                initial_expiry(item.component_type, collected_at),
                at,
            )
            self._insert_unit(unit)
            self._audit_unit(
                auditor,
                "component.derive",
                unit_id,
                f"{item.component_type.value} {item.volume_ml}ml from {donation_id}",
            )
            units.append(unit)
        return tuple(units)

    def pool_platelets(
        self, unit_ids: tuple[str, ...], *, actor: str, at: datetime
    ) -> ComponentUnit:
        with self._write(actor, at) as who:
            parents = self._fetch_many(unit_ids)
            plan = plan_pool(parents, at)
            digest = hashlib.sha256(",".join(sorted(unit_ids)).encode()).hexdigest()
            pool_id = self._checked_id(f"POOL-{digest[:POOL_ID_HASH_LENGTH].upper()}")
            locations = {parent.location_id for parent in parents}
            pool = ComponentUnit(
                pool_id,
                None,
                None,
                ComponentType.PLATELETS,
                plan.blood_group,
                ComponentStatus.QUARANTINED,
                plan.volume_ml,
                plan.collected_at,
                plan.expires_at,
                at,
                location_id=locations.pop() if len(locations) == 1 else None,
                notes=f"pool of {len(parents)} platelet units",
            )
            self._insert_unit(pool)
            for parent in parents:
                self._move(parent, ComponentStatus.POOLED)
                self._link(pool_id, parent.unit_id, "pooled")
                self._audit_unit(who, "component.pooled", parent.unit_id, f"into {pool_id}")
            self._audit_unit(who, "component.pool", pool_id, ",".join(plan.parent_ids))
            return pool

    def _fetch_many(self, unit_ids: tuple[str, ...]) -> Units:
        rows = self._store.query(
            f"SELECT {UNIT_COLUMNS} FROM component_units"
            " WHERE unit_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(unit_ids)),),
        )
        by_id = {str(row["unit_id"]): from_row(ComponentUnit, row) for row in rows}
        for unit_id in unit_ids:
            if unit_id not in by_id:
                unit_not_found(unit_id)
        return tuple(by_id[unit_id] for unit_id in unit_ids)

    def split_unit(
        self, unit_id: str, volumes_ml: tuple[int, ...], *, actor: str, at: datetime
    ) -> Units:
        with self._write(actor, at) as who:
            parent = self._fetch(unit_id)
            plan = plan_split(parent, volumes_ml, at)
            children: list[ComponentUnit] = []
            for index, volume in enumerate(plan.volumes_ml, start=1):
                child_id = self._checked_id(f"{unit_id}-S{index}")
                child = replace(
                    parent,
                    unit_id=child_id,
                    parent_unit_id=unit_id,
                    status=plan.status,
                    volume_ml=volume,
                    created_at=at,
                    discard_reason=None,
                )
                self._insert_unit(child)
                self._link(child_id, unit_id, "split")
                self._audit_unit(
                    who, "component.split_child", child_id, f"{volume}ml from {unit_id}"
                )
                children.append(child)
            self._move(parent, ComponentStatus.SPLIT)
            self._audit_unit(
                who, "component.split", unit_id, ",".join(child.unit_id for child in children)
            )
            return tuple(children)

    def make_cryoprecipitate(
        self,
        plasma_unit_id: str,
        *,
        actor: str,
        at: datetime,
        volume_ml: int = CRYO_DEFAULT_VOLUME_ML,
    ) -> ComponentUnit:
        with self._write(actor, at) as who:
            parent = self._fetch(plasma_unit_id)
            plan = plan_cryoprecipitate(parent, volume_ml, at)
            child_id = self._checked_id(f"{plasma_unit_id}-CRY1")
            child = ComponentUnit(
                child_id,
                parent.donation_id,
                plasma_unit_id,
                ComponentType.CRYOPRECIPITATE,
                parent.blood_group,
                parent.status,
                volume_ml,
                parent.collected_at,
                plan.expires_at,
                at,
                location_id=parent.location_id,
                frozen_at=at,
            )
            self._insert_unit(child)
            self._link(child_id, plasma_unit_id, "cryo_from_plasma")
            # The plasma is consumed by processing; ``split`` is the
            # documented consumption state, the relation says why.
            self._move(parent, ComponentStatus.SPLIT)
            self._audit_unit(who, "component.cryo", child_id, f"from plasma {plasma_unit_id}")
            self._audit_unit(who, "component.consumed_for_cryo", plasma_unit_id, f"into {child_id}")
            return child
