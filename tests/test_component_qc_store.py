"""Store: component QC recording, audit, monthly summary."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import ACTOR, NOW, refused, seed_unit
from veinline import component_qc as qc
from veinline.blood import ComponentType
from veinline.component_qc_store import ComponentQcStore
from veinline.store import Store

F = Fraction
P = qc.QcParameter
RED_PASS = ((P.VOLUME, F(280)), (P.HAEMOGLOBIN, F(52)),
            (P.HAEMATOCRIT, F("0.60")), (P.LEUCOCYTE_COUNT, F("0.3")))
PLATELET_PASS = ((P.VOLUME, F(300)), (P.PLATELET_COUNT, F(280)),
                 (P.LEUCOCYTE_COUNT, F("0.5")), (P.PH, F("7.0")))


def seed_red(store: Store, count: int, *, status: str = "available",
             created: datetime | None = None) -> list[str]:
    unit_ids = []
    for index in range(count):
        unit_id = f"RC-{index + 1}"
        seed_unit(store, unit_id, None, status=status,
                  collected_at=created or NOW - timedelta(days=4))
        unit_ids.append(unit_id)
    return unit_ids


def record(store: Store, sample_id: str, unit_id: str,
           measurements: tuple[tuple[qc.QcParameter, Fraction], ...] = RED_PASS,
           *, at: datetime = NOW, actor: str = ACTOR) -> qc.ComponentQcSample:
    return ComponentQcStore(store).record_sample(
        sample_id, unit_id, at, measurements=measurements, actor=actor)


def test_record_pass_persists_measurements_limits_and_audit(store: Store) -> None:
    seed_red(store, 1)
    sample = record(store, "QC-1", "RC-1")
    assert sample.outcome is qc.SampleOutcome.PASS and sample.actor == ACTOR
    assert sample.component_type is ComponentType.RED_CELLS
    measurements = ComponentQcStore(store).measurements_for("QC-1")
    assert [item.parameter for item in measurements] == [
        P.VOLUME, P.HAEMOGLOBIN, P.HAEMATOCRIT, P.LEUCOCYTE_COUNT]
    haemoglobin = measurements[1]
    assert haemoglobin.value == F(52) and haemoglobin.passed
    assert haemoglobin.lower_limit == F(40) and haemoglobin.upper_limit is None
    assert haemoglobin.criterion == F(9, 10)
    trail = store.audit_trail("component_qc", "QC-1")
    assert [row["action"] for row in trail] == ["component_qc.sampled"]
    assert "4/4 parameters" in trail[0]["detail"]


def test_failed_sample_is_recorded_with_reasons_and_audit(store: Store) -> None:
    seed_red(store, 1)
    failing = tuple((item, F(35) if item is P.HAEMOGLOBIN else value)
                    for item, value in RED_PASS)
    sample = record(store, "QC-1", "RC-1", failing)
    assert sample.outcome is qc.SampleOutcome.FAIL
    assert sample.reason_codes == ("haemoglobin_g_out_of_spec",)
    trail = store.audit_trail("component_qc", "QC-1")
    assert trail[0]["action"] == "component_qc.sample_failed"
    assert "haemoglobin_g" in trail[0]["detail"]


def test_duplicate_sample_and_second_sample_of_unit_refused(store: Store) -> None:
    seed_red(store, 2)
    record(store, "QC-1", "RC-1")
    refused("duplicate_sample", lambda: record(store, "QC-1", "RC-2"))
    refused("unit_already_sampled", lambda: record(store, "QC-2", "RC-1"))
    assert len(ComponentQcStore(store).list_samples()) == 1


def test_unknown_and_unsampleable_units_refused(store: Store) -> None:
    refused("unit_not_found", lambda: record(store, "QC-1", "RC-404"))
    for status in ("issued", "pooled", "split"):
        seed_unit(store, f"RC-{status}", None, status=status)
        refused("unit_not_sampleable",
                lambda status=status: record(store, f"QC-{status}", f"RC-{status}"))
    seed_unit(store, "RC-OLD", None, status="expired")
    assert record(store, "QC-OLD", "RC-OLD").outcome is qc.SampleOutcome.PASS


def test_sample_before_creation_and_blank_actor_refused(store: Store) -> None:
    seed_red(store, 1)
    refused("sampled_before_creation",
            lambda: record(store, "QC-1", "RC-1", at=NOW - timedelta(days=5)))
    refused("blank_actor", lambda: record(store, "QC-1", "RC-1", actor="  "))
    naive = datetime(2026, 12, 24, 10, 0)
    refused("naive_datetime", lambda: record(store, "QC-1", "RC-1", at=naive))


def test_recording_error_rolls_back_sample_and_audit(store: Store) -> None:
    seed_red(store, 1)
    refused("measurements_missing", lambda: record(store, "QC-1", "RC-1", RED_PASS[:-1]))
    assert ComponentQcStore(store).list_samples() == ()
    assert store.audit_trail("component_qc", "QC-1") == ()
    refused("qc_sample_not_found", lambda: ComponentQcStore(store).get_sample("QC-1"))


def test_list_samples_filters_by_component_and_unit(store: Store) -> None:
    seed_red(store, 1)
    seed_unit(store, "PLT-1", None, component_type="platelets", volume_ml=300)
    record(store, "QC-1", "RC-1")
    record(store, "QC-2", "PLT-1", PLATELET_PASS)
    qc_store = ComponentQcStore(store)
    assert [item.sample_id for item in qc_store.list_samples(
        component_type=ComponentType.PLATELETS)] == ["QC-2"]
    assert [item.sample_id for item in qc_store.list_samples(unit_id="RC-1")] == ["QC-1"]
    assert qc_store.get_sample("QC-2").component_type is ComponentType.PLATELETS


def test_summary_pass_rates_criterion_and_totals(store: Store) -> None:
    unit_ids = seed_red(store, 10)
    for index, unit_id in enumerate(unit_ids[:4]):
        measurements = RED_PASS if index else tuple(
            (item, F(35) if item is P.HAEMOGLOBIN else value)
            for item, value in RED_PASS)
        record(store, f"QC-{index + 1}", unit_id, measurements)
    summary = ComponentQcStore(store).summary("2026-12")
    assert (summary.production, summary.required, summary.sampled) == (10, 4, 4)
    assert summary.needs_attention
    red = next(item for item in summary.standings
               if item.component_type is ComponentType.RED_CELLS)
    assert red.plan.met and red.plan.sampled_fraction == F(2, 5)
    assert red.reason_codes == ("haemoglobin_g_criterion_missed",)
    assert red.criterion_failures == 1
    haemoglobin = next(item for item in red.parameters
                       if item.parameter is P.HAEMOGLOBIN)
    assert haemoglobin.pass_rate == F(3, 4) and haemoglobin.criterion_met is False
    assert haemoglobin.mean == F(191, 4)
    volume = next(item for item in red.parameters if item.parameter is P.VOLUME)
    assert volume.pass_rate == F(1) and volume.criterion_met is True
    idle = next(item for item in summary.standings
                if item.component_type is ComponentType.CRYOPRECIPITATE)
    assert idle.plan.production == 0 and not idle.needs_attention
    assert all(item.tested == 0 for item in idle.parameters)


def test_summary_sampling_shortfall_needs_attention(store: Store) -> None:
    for index in range(5):
        seed_unit(store, f"PLT-{index + 1}", None, component_type="platelets",
                  volume_ml=300)
    record(store, "QC-1", "PLT-1", PLATELET_PASS)
    summary = ComponentQcStore(store).summary("2026-12")
    platelets = next(item for item in summary.standings
                     if item.component_type is ComponentType.PLATELETS)
    assert (platelets.plan.required, platelets.plan.shortfall) == (4, 3)
    assert platelets.reason_codes == ("sampling_shortfall",)
    ph = next(item for item in platelets.parameters if item.parameter is P.PH)
    assert ph.pass_rate == F(1) and ph.criterion_met is True


def test_summary_month_isolation_and_bad_month(store: Store) -> None:
    seed_red(store, 1)
    january = datetime(2027, 1, 5, 9, 30, tzinfo=timezone.utc)
    record(store, "QC-1", "RC-1", at=january)
    qc_store = ComponentQcStore(store)
    december = qc_store.summary("2026-12")
    assert (december.production, december.sampled) == (1, 0)
    assert december.needs_attention  # one made, its one required sample missing
    january_summary = qc_store.summary("2027-01")
    assert (january_summary.production, january_summary.sampled) == (0, 1)
    assert not january_summary.needs_attention
    refused("bad_month", lambda: qc_store.summary("2026-13"))
