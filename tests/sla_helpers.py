"""Shared SLA factories: one definition spelling for every suite."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from billing_helpers import tariff_and_contract
from conftest import ACTOR
from order_helpers import make_hospital
from veinline.sla import SlaDefinition
from veinline.sla_store import SlaStore
from veinline.store import Store


def make_definition(**overrides: object) -> SlaDefinition:
    values: dict[str, object] = {
        "sla_id": "SLA-1", "hospital_id": "H-1", "contract_id": "CON-1",
        "effective_from": date(2026, 12, 1), "effective_to": date(2026, 12, 31),
        "emergency_minutes": 240, "urgent_minutes": 1440, "routine_minutes": 4320,
        "fill_rate_target": Fraction(19, 20), "on_time_target": Fraction(9, 10),
        "monthly_fee_minor": 100000, "fill_credit_percent": 5,
        "on_time_credit_percent": 5, "emergency_credit_percent": 10,
        "credit_cap_percent": 25, "actor": "nurse-1",
    }
    values.update(overrides)
    return SlaDefinition(**values)  # type: ignore[arg-type]


def seed_sla(store: Store, **overrides: object) -> SlaDefinition:
    """Hospital H-1, its active contract, and SLA-1 defined over it."""
    make_hospital(store)
    tariff_and_contract(store)
    return SlaStore(store).define(make_definition(**overrides), actor=ACTOR)
