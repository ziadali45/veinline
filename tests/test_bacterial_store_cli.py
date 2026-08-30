"""Bacterial screening store and CLI: dispositions move with events."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction
from pathlib import Path

from conftest import ACTOR, assert_blank_actor, audit_values, cli_json, cli_text, refused
from test_bacterial_domain import COLLECTED, event, positive, sample, siblings
from veinline import bacterial as bac
from veinline.bacterial_store import BacterialStore
from veinline.roles import is_mutation
from veinline.store import Store

AT = COLLECTED + timedelta(hours=31)


def assessment_of(payload: dict[str, object]) -> dict[str, object]:
    assessment = payload["assessment"]
    assert isinstance(assessment, dict)
    return assessment


def cli_sample(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, *SAMPLE_ARGS)


def cli_assess_text(db: Path, at: str, expect: int = 0) -> str:
    return cli_text(db, expect, "bacterial-screening", "assess", "BS-1", "--at", at)


def record_positive(area: BacterialStore) -> None:
    for item in positive():
        area.add_event(item, at=item.occurred_at, actor=ACTOR)


def test_store_positive_then_false_positive_moves_siblings(store: Store) -> None:
    area = BacterialStore(store)
    assert store.schema_version >= 74
    stored = area.record_sample(sample(), at=AT, actor=ACTOR)
    assert stored.actor == ACTOR and stored.status is bac.SampleStatus.INCUBATING
    for sibling in siblings():
        assert area.add_sibling(sibling, at=AT, actor=ACTOR).disposition \
            is bac.Disposition.NONE
    record_positive(area)
    judged = area.assessment("BS-1", at=COLLECTED + timedelta(hours=80))
    assert judged.status is bac.SampleStatus.POSITIVE
    assert [s.disposition for s in area.siblings("BS-1")] == [
        a.disposition for a in judged.sibling_actions]
    assert area.get_sample("BS-1").status is bac.SampleStatus.POSITIVE
    assert [s.sample_id for s in area.list_samples(status=bac.SampleStatus.POSITIVE)] == ["BS-1"]
    assert area.list_samples(unit_id="PLT-1", donation_id="DON-1")
    quiet = event(bac.EventKind.CONFIRMATORY_NEGATIVE, 60)
    area.add_event(quiet, at=quiet.occurred_at, actor=ACTOR)
    judged = area.assessment("BS-1", at=COLLECTED + timedelta(hours=100))
    assert judged.classification is bac.Classification.FALSE_POSITIVE and judged.releasable
    assert area.siblings("BS-1")[0].disposition is bac.Disposition.RELEASE
    assert area.get_sample("BS-1").classification is bac.Classification.FALSE_POSITIVE
    summary = area.summary()
    assert (summary.screened, summary.initial_positive, summary.false_positive) == (1, 1, 1)
    assert summary.false_rate_per_10000 == Fraction(10000)
    actions = audit_values(store, "action")
    assert "bacterial.sample" in actions and "bacterial.disposition" in actions
    assert set(audit_values(store, "actor")) == {ACTOR}


def test_store_patient_link_confirms_and_late_sibling_inherits(store: Store) -> None:
    area = BacterialStore(store)
    area.record_sample(sample(), at=AT, actor=ACTOR)
    record_positive(area)
    late = area.add_sibling(siblings()[1], at=COLLECTED + timedelta(hours=80), actor=ACTOR)
    assert late.disposition is bac.Disposition.RECALL_NOTICE
    judged = area.link_patient("BS-1", "staphylococcus_epidermidis",
                               at=COLLECTED + timedelta(hours=90), actor=ACTOR)
    assert judged.classification is bac.Classification.TRUE_POSITIVE
    assert judged.unit_disposition is bac.Disposition.LOOKBACK_REFERRAL
    assert area.get_sample("BS-1").transfused
    assert area.summary().true_rate_per_10000 == Fraction(10000)


def test_store_refusals(store: Store) -> None:
    area = BacterialStore(store)
    refused("bacterial_sample_not_incubating", lambda: area.record_sample(
        sample(status=bac.SampleStatus.POSITIVE), at=AT, actor=ACTOR))
    area.record_sample(sample(), at=AT, actor=ACTOR)
    refused("duplicate_bacterial_sample",
            lambda: area.record_sample(sample(unit_id="PLT-2"), at=AT, actor=ACTOR))
    refused("duplicate_bacterial_unit",
            lambda: area.record_sample(sample(sample_id="BS-2"), at=AT, actor=ACTOR))
    refused("blank_actor", lambda: area.record_sample(
        sample(sample_id="BS-3", unit_id="PLT-3"), at=AT, actor=" "))
    refused("bacterial_sample_not_found", lambda: area.get_sample("BS-404"))
    refused("bacterial_sibling_donation_mismatch", lambda: area.add_sibling(
        replace(siblings()[0], donation_id="DON-2"), at=AT, actor=ACTOR))
    refused("bacterial_sibling_is_unit", lambda: area.add_sibling(
        replace(siblings()[0], unit_id="PLT-1"), at=AT, actor=ACTOR))
    area.add_sibling(siblings()[0], at=AT, actor=ACTOR)
    refused("duplicate_bacterial_sibling",
            lambda: area.add_sibling(siblings()[0], at=AT, actor=ACTOR))
    early = event(bac.EventKind.NEGATIVE_TO_DATE, 2)
    refused("bacterial_negative_to_date_too_early",
            lambda: area.add_event(early, at=early.occurred_at, actor=ACTOR))
    assert area.events("BS-1") == ()  # refused event wrote nothing
    item = event(bac.EventKind.NEGATIVE_TO_DATE, 24)
    area.add_event(item, at=item.occurred_at, actor=ACTOR)
    refused("duplicate_bacterial_event",
            lambda: area.add_event(item, at=item.occurred_at, actor=ACTOR))
    refused("unknown_organism", lambda: area.link_patient(
        "BS-1", "mystery", at=AT, actor=ACTOR))
    refused("bad_page", lambda: area.list_samples(limit=0))


SAMPLE_ARGS = ("bacterial-screening", "sample", "BS-1", "--unit", "PLT-1",
               "--donation", "DON-1", "--kind", "pool",
               "--collected-at", "2027-01-10T09:00", "--sampled-at", "2027-01-11T15:00",
               "--inoculated-at", "2027-01-11T16:00", "--aerobic-ml", "9",
               "--anaerobic-ml", "9", "--at", "2027-01-11T16:00")


def test_cli_negative_to_date_flow_releases_with_extension(db: Path) -> None:
    payload = cli_json(db, 0, "--actor", ACTOR, *SAMPLE_ARGS)
    assert isinstance(payload["sample"], dict)
    assert payload["sample"]["unit_kind"] == "pool"
    # Incubating and not yet releasable: exit 1, not an error.
    cli_json(db, 1, "bacterial-screening", "assess", "BS-1", "--at", "2027-01-12T10:00")
    judged = cli_json(db, 0, "--actor", ACTOR, "bacterial-screening", "event", "BS-1",
                      "EV-1", "--kind", "negative_to_date",
                      "--occurred-at", "2027-01-12T16:00", "--at", "2027-01-12T16:00")
    assessment = assessment_of(judged)
    assert assessment["releasable"] is True
    shelf = assessment["shelf_life"]
    assert isinstance(shelf, dict) and shelf["shelf_days"] == 7 and shelf["extended"] is True
    text = cli_assess_text(db, "2027-01-13T09:00")
    assert "negative_to_date" in text and "shelf 7d" in text
    listing = cli_text(db, 0, "bacterial-screening", "list", "--status", "negative_to_date")
    assert "BS-1\tPLT-1\tpool\t18ml both" in listing
    summary = cli_json(db, 0, "bacterial-screening", "summary")
    assert summary["screened"] == 1 and summary["true_rate_per_10000"]["fraction"] == "0"  # type: ignore[index]


def test_cli_positive_quarantine_then_false_positive(db: Path) -> None:
    cli_sample(db)
    sibling = cli_json(db, 0, "--actor", ACTOR, "bacterial-screening", "sibling", "BS-1",
                       "RBC-1", "--donation", "DON-1", "--state", "issued",
                       "--hospital", "H-1", "--at", "2027-01-11T17:00")
    assert isinstance(sibling["sibling"], dict)
    assert sibling["sibling"]["disposition"] == "none"
    cli_json(db, 1, "--actor", ACTOR, "bacterial-screening", "event", "BS-1", "EV-1",
             "--kind", "positive_signal", "--bottle", "aerobic",
             "--occurred-at", "2027-01-12T10:00", "--at", "2027-01-12T10:00")
    judged = cli_json(db, 1, "bacterial-screening", "assess", "BS-1",
                      "--at", "2027-01-12T11:00")
    assessment = assessment_of(judged)
    assert assessment["unit_disposition"] == "quarantine"
    assert assessment["sibling_actions"] == [
        {"unit_id": "RBC-1", "state": "issued", "disposition": "recall_notice"}]
    assert assessment["time_to_positivity_hours"]["fraction"] == "18"  # type: ignore[index]
    # Summary exits 1 while the positive is unclassified.
    summary = cli_json(db, 1, "bacterial-screening", "summary")
    assert summary["pending_positive"] == 1
    assert summary["initial_rate_per_10000"]["fraction"] == "10000"  # type: ignore[index]
    for event_id, kind, extra in (
            ("EV-2", "gram_stain", ("--gram", "gram_positive_cocci")),
            ("EV-3", "organism_identified", ("--organism", "staphylococcus_epidermidis")),
            ("EV-4", "confirmatory_negative", ())):
        cli_json(db, 1 if kind != "confirmatory_negative" else 0, "--actor", ACTOR,
                 "bacterial-screening", "event", "BS-1", event_id, "--kind", kind,
                 "--occurred-at", "2027-01-13T10:00", "--at", "2027-01-13T10:00", *extra)
    text = cli_assess_text(db, "2027-01-13T11:00")
    assert "false_positive" in text and "RBC-1:no_action" in text
    assert "screened 1" in cli_text(db, 0, "bacterial-screening", "summary")


def test_cli_patient_link_and_bad_input(db: Path) -> None:
    cli_sample(db)
    cli_json(db, 1, "--actor", ACTOR, "bacterial-screening", "event", "BS-1", "EV-1",
             "--kind", "positive_signal", "--bottle", "both",
             "--occurred-at", "2027-01-12T10:00", "--at", "2027-01-12T10:00")
    judged = cli_json(db, 1, "--actor", ACTOR, "bacterial-screening", "patient", "BS-1",
                      "--organism", "staphylococcus_aureus", "--at", "2027-01-13T10:00")
    assessment = assessment_of(judged)
    assert assessment["classification"] == "true_positive"  # both bottles flagged
    assert assessment["unit_disposition"] == "lookback_referral"
    too_early = cli_json(db, 2, "--actor", ACTOR, "bacterial-screening", "sample", "BS-2",
                         "--unit", "PLT-2", "--donation", "DON-2", "--kind", "apheresis",
                         "--collected-at", "2027-01-10T09:00",
                         "--sampled-at", "2027-01-10T20:00",
                         "--inoculated-at", "2027-01-10T21:00", "--aerobic-ml", "9",
                         "--at", "2027-01-10T21:00")
    assert too_early["error"] == "bacterial_sample_too_early"
    unknown = cli_json(db, 2, "--actor", ACTOR, "bacterial-screening", "event", "BS-1",
                       "EV-9", "--kind", "organism_identified", "--organism", "mystery",
                       "--occurred-at", "2027-01-13T12:00", "--at", "2027-01-13T12:00")
    assert unknown["error"] == "unknown_organism"
    missing = cli_json(db, 1, "bacterial-screening", "assess", "BS-404")
    assert missing["error"] == "bacterial_sample_not_found"
    for verb in ("sample", "sibling", "event", "patient"):
        assert is_mutation([verb], "bacterial-screening"), verb
    for verb in ("assess", "list", "summary"):
        assert not is_mutation([verb], "bacterial-screening"), verb
    assert_blank_actor(db, *SAMPLE_ARGS)
