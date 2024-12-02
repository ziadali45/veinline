"""Factories for apheresis tests, built on the shared conftest clock."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, NOW
from veinline.apheresis import (
    ApheresisMachine,
    Appointment,
    AppointmentStatus,
    MachineStatus,
    Procedure,
)
from veinline.apheresis_store import ApheresisStore
from veinline.store import Store

# NOW is 2026-12-24 09:30 UTC; the default booking is next morning.
START = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)


def make_machine(machine_id: str = "APH-1", *, site: str = "North Hall",
                 procedures: tuple[str, ...] = ("platelet", "plasma"),
                 status: MachineStatus = MachineStatus.ACTIVE) -> ApheresisMachine:
    return ApheresisMachine(machine_id, site, procedures, status)


def make_appointment(appointment_id: str = "APT-1", *, donor_id: str = "D-1",
                     machine_id: str = "APH-1", procedure: Procedure = Procedure.PLATELET,
                     starts_at: datetime = START,
                     status: AppointmentStatus = AppointmentStatus.BOOKED) -> Appointment:
    return Appointment(appointment_id, donor_id, machine_id, procedure, starts_at,
                       procedure.duration_minutes, status)


def register(store: Store, machine_id: str = "APH-1", **kwargs: object) -> ApheresisMachine:
    return ApheresisStore(store).register_machine(
        make_machine(machine_id, **kwargs), actor=ACTOR)  # type: ignore[arg-type]


def book(store: Store, appointment_id: str = "APT-1", *, now: datetime = NOW,
         **kwargs: object) -> Appointment:
    return ApheresisStore(store).book_appointment(
        make_appointment(appointment_id, **kwargs), actor=ACTOR, now=now)  # type: ignore[arg-type]


def hours_after_start(hours: float) -> datetime:
    return START + timedelta(hours=hours)
