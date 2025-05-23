"""EQA store: lifecycle guards, scoring on read, corrective linkage."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from eqa_helpers import make_distribution, make_result, make_sample, make_scheme
from quality_helpers import make_capa, make_nc
from veinline.eqa import CorrectiveActionLink, DistributionStatus, PerformanceClass
from veinline.eqa_store import EqaStore
from veinline.quality_store import QualityStore
from veinline.store import Store


def seed_open(store: Store, *, samples: int = 1) -> EqaStore:
    """Scheme + open distribution DIST-1 with unassigned samples SMP-1.."""
    eqa = EqaStore(store)
    eqa.add_scheme(make_scheme(), actor=ACTOR)
    eqa.add_distribution(make_distribution(), actor=ACTOR)
    for index in range(1, samples + 1):
        eqa.add_sample(make_sample(f"SMP-{index}", assigned_value=None, assigned_sd=None),
                       actor=ACTOR)
    eqa.transition_distribution("DIST-1", DistributionStatus.OPEN, actor=ACTOR, at=NOW)
    return eqa


def evaluate(eqa: EqaStore, *, assigned: str = "100", sd: str = "5") -> None:
    eqa.transition_distribution("DIST-1", DistributionStatus.SUBMITTED, actor=ACTOR, at=NOW)
    for sample in eqa.list_samples("DIST-1"):
        eqa.assign_sample(sample.sample_id, Decimal(assigned), Decimal(sd),
                          actor=ACTOR, at=NOW)
    eqa.transition_distribution("DIST-1", DistributionStatus.EVALUATED, actor=ACTOR, at=NOW)


def test_scheme_and_distribution_registration(store: Store) -> None:
    eqa = EqaStore(store)
    assert eqa.add_scheme(make_scheme(), actor=ACTOR).provider == "NEQAS"
    refused("duplicate_scheme", lambda: eqa.add_scheme(make_scheme(), actor=ACTOR))
    refused("scheme_not_found", lambda: eqa.get_scheme("EQA-9"))
    refused("blank_actor", lambda: eqa.add_scheme(make_scheme("EQA-2"), actor=" "))
    assert [s.scheme_id for s in eqa.list_schemes()] == ["EQA-1"]
    assert eqa.list_schemes(discipline=eqa.get_scheme("EQA-1").discipline)
    refused("scheme_not_found",
            lambda: eqa.add_distribution(make_distribution(scheme_id="EQA-9"), actor=ACTOR))
    refused("distribution_must_start_planned", lambda: eqa.add_distribution(
        make_distribution(status=DistributionStatus.OPEN), actor=ACTOR))
    eqa.add_distribution(make_distribution(), actor=ACTOR)
    refused("duplicate_distribution",
            lambda: eqa.add_distribution(make_distribution(), actor=ACTOR))
    refused("duplicate_distribution_reference", lambda: eqa.add_distribution(
        make_distribution("DIST-2"), actor=ACTOR))
    assert eqa.add_distribution(make_distribution("DIST-2", reference="2026/12"),
                                actor=ACTOR).reference == "2026/12"
    assert [d.distribution_id for d in eqa.list_distributions(scheme_id="EQA-1")] == \
        ["DIST-1", "DIST-2"]
    assert eqa.list_distributions(status=DistributionStatus.OPEN) == ()
    refused("scheme_not_found", lambda: eqa.list_distributions(scheme_id="EQA-9"))
    refused("distribution_not_found", lambda: eqa.get_distribution("DIST-9"))


def test_sample_rules(store: Store) -> None:
    eqa = seed_open(store)
    refused("sample_must_start_unassigned",
            lambda: eqa.add_sample(make_sample("SMP-2"), actor=ACTOR))
    refused("duplicate_sample", lambda: eqa.add_sample(
        make_sample(assigned_value=None, assigned_sd=None), actor=ACTOR))
    refused("distribution_not_found", lambda: eqa.add_sample(
        make_sample("SMP-2", distribution_id="DIST-9", assigned_value=None,
                    assigned_sd=None), actor=ACTOR))
    refused("sample_not_found", lambda: eqa.get_sample("SMP-9"))
    refused("distribution_not_found", lambda: eqa.list_samples("DIST-9"))
    assert [s.sample_id for s in eqa.list_samples("DIST-1")] == ["SMP-1"]
    refused("distribution_not_submitted",
            lambda: eqa.assign_sample("SMP-1", Decimal("100"), Decimal("5"),
                                      actor=ACTOR, at=NOW))
    eqa.record_result(make_result(z="1"), actor=ACTOR)
    eqa.transition_distribution("DIST-1", DistributionStatus.SUBMITTED, actor=ACTOR, at=NOW)
    refused("distribution_not_accepting_samples", lambda: eqa.add_sample(
        make_sample("SMP-2", assigned_value=None, assigned_sd=None), actor=ACTOR))
    refused("assigned_sd_not_positive",
            lambda: eqa.assign_sample("SMP-1", Decimal("100"), Decimal("0"),
                                      actor=ACTOR, at=NOW))
    assigned = eqa.assign_sample("SMP-1", Decimal("100.0"), Decimal("5.00"),
                                 actor=ACTOR, at=NOW)
    assert assigned.assigned_value == Decimal("100")  # canonical decimal text
    refused("sample_already_assigned",
            lambda: eqa.assign_sample("SMP-1", Decimal("101"), Decimal("5"),
                                      actor=ACTOR, at=NOW))


def test_distribution_lifecycle_guards(store: Store) -> None:
    eqa = EqaStore(store)
    eqa.add_scheme(make_scheme(), actor=ACTOR)
    eqa.add_distribution(make_distribution(), actor=ACTOR)
    eqa.transition_distribution("DIST-1", DistributionStatus.OPEN, actor=ACTOR, at=NOW)
    refused("distribution_has_no_samples", lambda: eqa.transition_distribution(
        "DIST-1", DistributionStatus.SUBMITTED, actor=ACTOR, at=NOW))
    eqa.add_sample(make_sample(assigned_value=None, assigned_sd=None), actor=ACTOR)
    refused("distribution_has_no_results", lambda: eqa.transition_distribution(
        "DIST-1", DistributionStatus.SUBMITTED, actor=ACTOR, at=NOW))
    eqa.record_result(make_result(z="0.5"), actor=ACTOR)
    eqa.transition_distribution("DIST-1", DistributionStatus.SUBMITTED, actor=ACTOR, at=NOW)
    refused("samples_unassigned", lambda: eqa.transition_distribution(
        "DIST-1", DistributionStatus.EVALUATED, actor=ACTOR, at=NOW))
    eqa.assign_sample("SMP-1", Decimal("100"), Decimal("5"), actor=ACTOR, at=NOW)
    eqa.transition_distribution("DIST-1", DistributionStatus.EVALUATED, actor=ACTOR, at=NOW)
    closed = eqa.transition_distribution("DIST-1", DistributionStatus.CLOSED,
                                         actor=ACTOR, at=NOW)
    assert closed.status is DistributionStatus.CLOSED
    refused("invalid_distribution_transition", lambda: eqa.transition_distribution(
        "DIST-1", DistributionStatus.OPEN, actor=ACTOR, at=NOW))


def test_cancelled_distribution_accepts_nothing(store: Store) -> None:
    eqa = seed_open(store)
    eqa.transition_distribution("DIST-1", DistributionStatus.CANCELLED, actor=ACTOR, at=NOW)
    refused("distribution_not_accepting_results",
            lambda: eqa.record_result(make_result(), actor=ACTOR))
    refused("distribution_not_accepting_samples", lambda: eqa.add_sample(
        make_sample("SMP-2", assigned_value=None, assigned_sd=None), actor=ACTOR))


def test_record_result_rules_and_scoring(store: Store) -> None:
    eqa = seed_open(store, samples=2)
    outcome = eqa.record_result(make_result(z="2"), actor=ACTOR)
    assert outcome.scored is None  # still blind
    refused("duplicate_result", lambda: eqa.record_result(make_result(z="0"), actor=ACTOR))
    refused("duplicate_participant_result",
            lambda: eqa.record_result(make_result("RES-2", z="0"), actor=ACTOR))
    eqa.add_distribution(make_distribution("DIST-2", reference="2026/12"), actor=ACTOR)
    eqa.add_sample(make_sample("SMP-9", distribution_id="DIST-2", assigned_value=None,
                               assigned_sd=None), actor=ACTOR)
    refused("result_sample_mismatch", lambda: eqa.record_result(
        make_result("RES-2", sample_id="SMP-9", participant_id="LAB-2"), actor=ACTOR))
    refused("result_before_issued", lambda: eqa.record_result(
        make_result("RES-3", sample_id="SMP-2", participant_id="LAB-2",
                    reported_at=NOW - timedelta(days=40)), actor=ACTOR))
    refused("result_not_found", lambda: eqa.get_result("RES-9"))
    eqa.record_result(make_result("RES-4", z="3", sample_id="SMP-2"), actor=ACTOR)
    evaluate(eqa)
    scored = eqa.scored_results(participant_id="LAB-1")
    assert [(entry.z, entry.classification) for entry in scored] == [
        (Fraction(2), PerformanceClass.SATISFACTORY),
        (Fraction(3), PerformanceClass.QUESTIONABLE)]
    assert [r.result_id for r in eqa.list_results(analyte="haemoglobin")] == ["RES-1", "RES-4"]
    assert eqa.list_results(analyte="platelets") == ()
    assert eqa.list_results(distribution_id="DIST-1", participant_id="LAB-9") == ()
    refused("distribution_not_found", lambda: eqa.list_results(distribution_id="DIST-9"))
    late = eqa.record_result(make_result("RES-5", z="4", participant_id="LAB-2"), actor=ACTOR)
    assert late.scored is not None
    assert late.scored.classification is PerformanceClass.UNSATISFACTORY


def seed_quality(store: Store) -> None:
    quality = QualityStore(store)
    quality.raise_nonconformance(make_nc(), actor=ACTOR)
    quality.investigate_nonconformance("NC-1", actor=ACTOR, root_cause="pipette drift")
    quality.add_capa_action(make_capa(), actor=ACTOR)


def test_corrective_linkage_and_close_guard(store: Store) -> None:
    eqa = seed_open(store, samples=2)
    eqa.record_result(make_result(z="4"), actor=ACTOR)
    eqa.record_result(make_result("RES-2", z="0", sample_id="SMP-2"), actor=ACTOR)
    evaluate(eqa)
    link = CorrectiveActionLink("LINK-1", "RES-1", "z 4 investigated",
                                nonconformance_id="NC-1", capa_id="CAPA-1")
    refused("poor_results_unlinked", lambda: eqa.transition_distribution(
        "DIST-1", DistributionStatus.CLOSED, actor=ACTOR, at=NOW))
    refused("nonconformance_not_found", lambda: eqa.link_corrective_action(link, actor=ACTOR))
    seed_quality(store)
    refused("capa_action_not_found", lambda: eqa.link_corrective_action(
        replace(link, capa_id="CAPA-9"), actor=ACTOR))
    refused("corrective_link_requires_poor_result", lambda: eqa.link_corrective_action(
        replace(link, link_id="LINK-2", result_id="RES-2"), actor=ACTOR))
    refused("result_not_found", lambda: eqa.link_corrective_action(
        replace(link, result_id="RES-9"), actor=ACTOR))
    assert eqa.link_corrective_action(link, actor=ACTOR).capa_id == "CAPA-1"
    refused("duplicate_link", lambda: eqa.link_corrective_action(link, actor=ACTOR))
    refused("duplicate_corrective_link", lambda: eqa.link_corrective_action(
        replace(link, link_id="LINK-3"), actor=ACTOR))
    assert [entry.link_id for entry in eqa.list_links(result_id="RES-1")] == ["LINK-1"]
    refused("result_not_found", lambda: eqa.list_links(result_id="RES-9"))
    refused("link_not_found", lambda: eqa.get_link("LINK-9"))
    assert eqa.transition_distribution("DIST-1", DistributionStatus.CLOSED,
                                       actor=ACTOR, at=NOW).status \
        is DistributionStatus.CLOSED


def test_unassigned_result_cannot_be_linked(store: Store) -> None:
    eqa = seed_open(store)
    eqa.record_result(make_result(z="9"), actor=ACTOR)
    seed_quality(store)
    refused("corrective_link_requires_poor_result", lambda: eqa.link_corrective_action(
        CorrectiveActionLink("LINK-1", "RES-1", "too soon", nonconformance_id="NC-1"),
        actor=ACTOR))


def test_performance_and_distribution_summary(store: Store) -> None:
    eqa = seed_open(store, samples=3)
    for index, z in enumerate(["4", "4", "0"], start=1):
        eqa.record_result(make_result(f"RES-{index}", z=z, sample_id=f"SMP-{index}",
                                      reported_at=NOW + timedelta(days=index)), actor=ACTOR)
    eqa.record_result(make_result("RES-9", z="0", participant_id="LAB-2"), actor=ACTOR)
    evaluate(eqa)
    performance = eqa.performance("LAB-1")
    assert performance.overall.unsatisfactory == 2
    assert performance.overall.satisfactory_rate == Fraction(1, 3)
    assert performance.persistent_analytes == ("haemoglobin",)
    assert [entry.result.result_id for entry in performance.unlinked_poor] == ["RES-1", "RES-2"]
    narrowed = eqa.performance("LAB-1", analyte="platelets")
    assert narrowed.overall.count == 0 and narrowed.by_analyte["haemoglobin"].count == 3
    assert eqa.performance("LAB-9").overall.count == 0
    summary = eqa.distribution_summary("DIST-1")
    assert (summary.sample_count, summary.assigned_count, summary.result_count,
            summary.scored_count) == (3, 3, 4, 4)
    assert (summary.satisfactory, summary.questionable, summary.unsatisfactory) == (2, 0, 2)
    assert summary.participants == ("LAB-1", "LAB-2") and summary.unlinked_poor == 2
    assert summary.worst_classification is PerformanceClass.UNSATISFACTORY
    refused("distribution_not_found", lambda: eqa.distribution_summary("DIST-9"))


def test_summary_worst_classification_bands(store: Store) -> None:
    eqa = seed_open(store)
    assert eqa.distribution_summary("DIST-1").worst_classification is None
    eqa.record_result(make_result(z="2.5"), actor=ACTOR)
    evaluate(eqa)
    summary = eqa.distribution_summary("DIST-1")
    assert summary.worst_classification is PerformanceClass.QUESTIONABLE
    assert summary.distribution.closes_on == date(2026, 12, 20)
