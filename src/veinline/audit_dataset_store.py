"""Persistence for national transfusion audit dataset submissions.

One transaction per submission, actor required, audit row in the
same write. A site returns once per indicator and period: a second
return for the same cell is refused rather than overwriting the
first, because the national dataset must not quietly restate
history. Benchmark peers are the same indicator and period from
other sites whose returns are complete enough to judge; ineligible
peers are excluded and counted in the result, never silently used
or silently dropped. The submitting site is always in its own peer
set, even when its return is incomplete, so it can see where it
stands while its flag says the return needs attention.
"""

from __future__ import annotations

from fractions import Fraction

from veinline import audit_dataset as ad
from veinline.failures import block
from veinline.repository import Repository


class AuditDatasetStore(Repository):
    """Site submissions, their completeness rows, and benchmarking."""

    def submit(self, submission: ad.AuditDatasetSubmission,
               fields: tuple[ad.FieldCompleteness, ...], *,
               actor: str) -> tuple[ad.AuditDatasetSubmission, ad.ValidationReport]:
        """Store one return and report its completeness verdict."""
        checked, checked_fields = ad.validate_submission(submission, fields)
        if checked.actor != actor.strip():
            block("submission actor must match the submitting actor",
                  "audit_dataset_actor_mismatch")
        with self._write(actor, checked.submitted_at) as submitter:
            self._require_new("audit_dataset_submissions", checked.submission_id,
                              "duplicate_audit_dataset_submission")
            if self._exists(
                    "SELECT 1 FROM audit_dataset_submissions WHERE site_code = ?"
                    " AND period_start = ? AND period_end = ? AND indicator = ?",
                    (checked.site_code, checked.period_start.isoformat(),
                     checked.period_end.isoformat(), checked.indicator.value)):
                block(f"{checked.site_code} already returned {checked.indicator.value}"
                      f" for {checked.period_start}..{checked.period_end}",
                      "duplicate_audit_dataset_return")
            self._insert("audit_dataset_submissions", checked)
            for item in checked_fields:
                self._insert("audit_dataset_completeness", item)
            report = ad.validation_report(checked, checked_fields)
            detail = (f"{checked.site_code} {checked.indicator.value}"
                      f" {checked.period_start}..{checked.period_end}"
                      f" rate {checked.rate} completeness {report.completeness}"
                      f" issues {','.join(report.issues) or 'none'}")
            self._audit_event(submitter, "audit_dataset.submit",
                              checked.submission_id, detail)
        return self.get_submission(checked.submission_id), report

    def get_submission(self, submission_id: str) -> ad.AuditDatasetSubmission:
        return self._get("audit_dataset_submissions", submission_id.strip(),
                         "audit_dataset_submission_not_found", ad.AuditDatasetSubmission)

    def fields_for(self, submission_id: str) -> tuple[ad.FieldCompleteness, ...]:
        self.get_submission(submission_id)
        rows = self._page("audit_dataset_completeness",
                          {"submission_id": submission_id.strip()}, "field_name",
                          ad.FieldCompleteness, limit=100)
        order = {name: index for index, name in enumerate(ad.FIELD_WEIGHTS)}
        return tuple(sorted(rows, key=lambda item: order[item.field_name]))

    def list_submissions(self, *, site_code: str | None = None,
                         indicator: ad.AuditIndicator | None = None,
                         limit: int = 100,
                         offset: int = 0) -> tuple[ad.AuditDatasetSubmission, ...]:
        filters: dict[str, object] = {"site_code": site_code, "indicator": indicator}
        return self._page("audit_dataset_submissions", filters,
                          "period_start, site_code, submission_id",
                          ad.AuditDatasetSubmission, limit=limit, offset=offset)

    def validate(self, submission_id: str) -> ad.ValidationReport:
        """Re-derive the completeness verdict from stored rows."""
        submission = self.get_submission(submission_id)
        return ad.validation_report(submission, self.fields_for(submission_id))

    def benchmark(self, submission_id: str) -> ad.Benchmark:
        """Benchmark one return against eligible same-period peers."""
        submission = self.get_submission(submission_id)
        own_fields = self.fields_for(submission_id)
        peers: list[ad.PeerRate] = []
        excluded = 0
        for peer in self._peer_candidates(submission):
            peer_fields = self.fields_for(peer.submission_id)
            score = ad.completeness_score(peer_fields)
            if peer.submission_id == submission.submission_id:
                peers.append(ad.PeerRate(peer.site_code, peer.numerator,
                                         peer.denominator, score or Fraction(0)))
            elif ad.peer_eligible(peer, peer_fields) and score is not None:
                peers.append(ad.PeerRate(peer.site_code, peer.numerator,
                                         peer.denominator, score))
            else:
                excluded += 1
        return ad.benchmark(submission, own_fields, tuple(peers),
                            excluded_peers=excluded)

    def _peer_candidates(
            self, submission: ad.AuditDatasetSubmission,
    ) -> tuple[ad.AuditDatasetSubmission, ...]:
        return self._query_records(
            ad.AuditDatasetSubmission,
            "SELECT * FROM audit_dataset_submissions WHERE indicator = ?"
            " AND period_start = ? AND period_end = ?"
            " ORDER BY site_code, submission_id",
            (submission.indicator.value, submission.period_start.isoformat(),
             submission.period_end.isoformat()))
