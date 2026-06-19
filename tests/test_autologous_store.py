"""Autologous persistence: audited enrolment, banking, transitions."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import ACTOR, audit_values, refused
from veinline import autologous as au
from veinline.autologous_store import AutologousStore
from veinline.store import Store

AT = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def programme() -> au.AutologousProgramme:
    return au.AutologousProgramme(
        programme_id="AP-1", patient_ref="PAT-9",
        surgery_on=date(2027, 1, 15), units_requested=3,
        enrolled_on=date(2026, 12, 1))


def enrolled(store: Store) -> AutologousStore:
    area = AutologousStore(store)
    plan = area.enrol(programme(), at=AT, actor=ACTOR)
    assert plan.feasible
    return area


def test_enrol_bank_transfuse_flow_is_audited(store: Store) -> None:
    area = enrolled(store)
    unit = area.bank("AU-1", "AP-1", donated_on=date(2026, 12, 29),
                     haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR)
    assert unit.expires_on == date(2027, 2, 9) and unit.actor == ACTOR
    moved = area.transition("AU-1", au.UnitStatus.TRANSFUSED,
                            on=date(2027, 1, 15), at=AT, actor=ACTOR)
    assert moved.status is au.UnitStatus.TRANSFUSED
    assert audit_values(store, "action") == [
        "autologous.enrol", "autologous.bank", "autologous.transfused"]
    assert set(audit_values(store, "actor")) == {ACTOR}


def test_store_refusals_are_typed(store: Store) -> None:
    area = enrolled(store)
    refused("duplicate_autologous_programme",
            lambda: area.enrol(programme(), at=AT, actor=ACTOR))
    refused("autologous_programme_not_found",
            lambda: area.bank("AU-1", "AP-9", donated_on=date(2026, 12, 29),
                              haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR))
    area.bank("AU-1", "AP-1", donated_on=date(2026, 12, 29),
              haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR)
    refused("duplicate_autologous_unit",
            lambda: area.bank("AU-1", "AP-1", donated_on=date(2027, 1, 5),
                              haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR))
    refused("autologous_interval_too_short",
            lambda: area.bank("AU-2", "AP-1", donated_on=date(2027, 1, 2),
                              haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR))
    refused("blank_actor",
            lambda: area.transition("AU-1", au.UnitStatus.DISCARDED,
                                    on=date(2027, 1, 16), at=AT, actor=" "))


def test_reserve_and_listing_derive_live(store: Store) -> None:
    area = enrolled(store)
    for index, day in enumerate(
            [date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12)]):
        area.bank(f"AU-{index + 1}", "AP-1", donated_on=day,
                  haemoglobin_g_l=Fraction(128), at=AT, actor=ACTOR)
    reserve = area.reserve("AP-1", surgery_on=date(2027, 2, 20))
    assert (reserve.usable, reserve.shortfall) == (1, 2)
    assert [item.programme_id for item in area.list_programmes(
        status=au.ProgrammeStatus.ACTIVE)] == ["AP-1"]
    assert len(area.units("AP-1")) == 3
