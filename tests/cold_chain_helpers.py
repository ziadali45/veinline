"""Factories for cold-chain qualification tests."""

from __future__ import annotations

from datetime import date, datetime
from fractions import Fraction

from conftest import ACTOR, NOW
from veinline import cold_chain as cc
from veinline.blood import ComponentType
from veinline.cold_chain_store import ColdChainStore
from veinline.equipment import Equipment, EquipmentKind, EquipmentStatus
from veinline.equipment_store import EquipmentStore
from veinline.store import Store

RED = ComponentType.RED_CELLS
F = Fraction


def protocol_checks(stage: cc.QualificationStage, *, fail_first: bool = False,
                    ) -> tuple[tuple[str, cc.CheckResult], ...]:
    return tuple((item, cc.CheckResult.FAIL if fail_first and index == 0
                  else cc.CheckResult.PASS)
                 for index, item in enumerate(cc.PROTOCOLS[stage]))


def checks_text(stage: cc.QualificationStage, *, fail_first: bool = False) -> str:
    return ",".join(f"{item}:{result.value}"
                    for item, result in protocol_checks(stage, fail_first=fail_first))


def seed_equipment(store: Store, equipment_id: str = "EQ-1",
                   kind: EquipmentKind = EquipmentKind.FRIDGE,
                   status: EquipmentStatus = EquipmentStatus.IN_SERVICE) -> None:
    calibration = date(2027, 1, 1) if kind.needs_calibration else None
    EquipmentStore(store).add_equipment(Equipment(
        equipment_id, kind, f"SN-{equipment_id}", "Cold room", calibration,
        date(2027, 6, 1), status), actor=ACTOR)


def store_qualify(store: Store, qualification_id: str, stage: cc.QualificationStage, *,
                  equipment_id: str = "EQ-1", at: datetime = NOW,
                  fail: bool = False) -> cc.Qualification:
    return ColdChainStore(store).qualify(
        qualification_id, equipment_id, RED, stage, at,
        checks=protocol_checks(stage, fail_first=fail), setpoint=F(4), alarm_low=F(3),
        alarm_high=F(11, 2), delay_minutes=5, actor=ACTOR)


def qualify_all(store: Store) -> None:
    for stage in cc.QualificationStage:
        store_qualify(store, f"Q-{stage.value.upper()}", stage)


def store_mapping(store: Store, mapping_id: str = "MAP-1", *, warm: bool = False,
                  at: datetime = NOW) -> cc.MappingStudy:
    hot = ("9", "9") if warm else ("5", "6")
    series = tuple(cc.ProbeSeries(probe_id, tuple(F(text) for text in readings))
                   for probe_id, readings in (("P1", ("3", "4")), ("P2", ("4", "5")),
                                              ("P3", hot)))
    return ColdChainStore(store).record_mapping(
        mapping_id, "EQ-1", RED, at, series=series, interval_minutes=30, actor=ACTOR)
