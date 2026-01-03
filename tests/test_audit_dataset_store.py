"""Audit dataset store: audited submissions, duplicates, peer exclusion."""

from __future__ import annotations

from fractions import Fraction

from conftest import ACTOR, refused
from test_audit_dataset_domain import fields, submission
from veinline import audit_dataset as ad
from veinline.audit_dataset_store import AuditDatasetStore
from veinline.store import Store


def submit(store: Store, sub: ad.AuditDatasetSubmission,
           rows: tuple[ad.FieldCompleteness, ...] | None = None) -> ad.ValidationReport:
    _, report = AuditDatasetStore(store).submit(
        sub, rows if rows is not None else fields(sub.eligible_cases), actor=ACTOR)
    return report


def test_submit_stores_fields_actor_and_audit_row(store: Store) -> None:
    dataset = AuditDatasetStore(store)
    stored, report = dataset.submit(submission(actor=ACTOR), fields(), actor=ACTOR)
    assert report.complete and stored.rate == Fraction(4, 5)
    assert [item.field_name for item in dataset.fields_for("SUB-1")] == list(ad.FIELD_WEIGHTS)
    assert dataset.validate("SUB-1") == report
    assert dataset.list_submissions(site_code="SITE-A") == (stored,)
    assert dataset.list_submissions(indicator=ad.AuditIndicator.COMPONENT_WASTAGE) == ()
    rows = store.query("SELECT actor, action, entity_id FROM audit_log")
    assert [(row["actor"], row["action"], row["entity_id"]) for row in rows] == [
        (ACTOR, "audit_dataset.submit", "SUB-1")]


def test_submit_refuses_duplicates_and_actor_mismatch(store: Store) -> None:
    submit(store, submission(actor=ACTOR))
    refused("duplicate_audit_dataset_submission",
            lambda: submit(store, submission(actor=ACTOR, site_code="SITE-B")))
    refused("duplicate_audit_dataset_return",
            lambda: submit(store, submission(actor=ACTOR, submission_id="SUB-2")))
    refused("audit_dataset_actor_mismatch",
            lambda: submit(store, submission(submission_id="SUB-3", site_code="SITE-C")))
    refused("blank_actor", lambda: AuditDatasetStore(store).submit(
        submission(actor=" ", submission_id="SUB-4", site_code="SITE-D"), fields(), actor=" "))
    refused("audit_dataset_submission_not_found",
            lambda: AuditDatasetStore(store).get_submission("SUB-404"))


def test_benchmark_excludes_incomplete_peers_but_counts_them(store: Store) -> None:
    submit(store, submission(actor=ACTOR))  # SITE-A 80/100
    submit(store, submission(actor=ACTOR, submission_id="SUB-2", site_code="SITE-B",
                             numerator=60))
    submit(store, submission(actor=ACTOR, submission_id="SUB-3", site_code="SITE-C",
                             numerator=90))
    # SITE-D returns with no indication recorded: stored, flagged,
    # and excluded from everyone else's peer set.
    report = submit(store, submission(actor=ACTOR, submission_id="SUB-4",
                                      site_code="SITE-D", numerator=10),
                    fields(indication=0))
    assert report.issues == ("completeness_below_threshold",)
    result = AuditDatasetStore(store).benchmark("SUB-1")
    assert result.peers == 3 and result.excluded_peers == 1
    assert result.pooled_rate == Fraction(23, 30)  # (80+60+90)/300
    assert result.percentile == Fraction(1, 2) and result.rank == 2
    # The incomplete site still benchmarks itself, flagged.
    own = AuditDatasetStore(store).benchmark("SUB-4")
    assert own.peers == 4 and own.excluded_peers == 0 and own.needs_attention
    assert own.flag is ad.OutlierFlag.OUTLIER and own.adverse
