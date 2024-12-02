"""Apheresis repository: machines, booking rules, lifecycle, reports."""

from __future__ import annotations

from apheresis_helpers import make_machine, register
from conftest import ACTOR, refused
from veinline.apheresis import MachineStatus, Procedure
from veinline.apheresis_store import ApheresisStore
from veinline.store import Store


def test_register_and_get_machine(store: Store) -> None:
    created = register(store)
    assert ApheresisStore(store).get_machine("APH-1") == created
    trail = store.audit_trail("apheresis_machine", "APH-1")
    assert [(row["action"], row["actor"]) for row in trail] == [
        ("apheresis_machine.register", ACTOR)]
    assert trail[0]["detail"] == "North Hall: platelet, plasma"


def test_register_machine_refusals(store: Store) -> None:
    register(store)
    refused("duplicate_machine", lambda: register(store, site="South Hall"))
    refused("machine_must_start_active",
            lambda: register(store, "APH-2", status=MachineStatus.MAINTENANCE))
    refused("blank_actor",
            lambda: ApheresisStore(store).register_machine(make_machine("APH-3"), actor=" "))
    refused("machine_not_found", lambda: ApheresisStore(store).get_machine("APH-404"))


def test_list_machines_filters(store: Store) -> None:
    register(store)
    register(store, "APH-2", site="South Hall", procedures=("red_cell_exchange",))
    register(store, "APH-3", procedures=("plasma",))
    apheresis = ApheresisStore(store)
    ApheresisStore(store).transition_machine("APH-3", MachineStatus.MAINTENANCE, actor=ACTOR)
    assert [m.machine_id for m in apheresis.list_machines()] == ["APH-1", "APH-3", "APH-2"]
    assert [m.machine_id for m in apheresis.list_machines(site="north hall")] == ["APH-1", "APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(procedure=Procedure.PLASMA)] == [
        "APH-1", "APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(
        status=MachineStatus.MAINTENANCE)] == ["APH-3"]
    assert [m.machine_id for m in apheresis.list_machines(limit=1, offset=2)] == ["APH-2"]
    refused("bad_page", lambda: apheresis.list_machines(limit=0))
