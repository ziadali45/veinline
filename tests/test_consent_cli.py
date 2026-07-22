"""Consent CLI: grant/withdraw/summary exits, payloads, role verbs."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, assert_blank_actor, cli_json, cli_text, fraction_at
from veinline.roles import is_mutation

AT = "2026-12-26T09:00"


def grant(db: Path, expect: int, grant_id: str, scope: str,
          *extra: str) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "consent", "grant", "D-1",
                    "--id", grant_id, "--scope", scope, "--at", AT, *extra)


def covered(db: Path) -> None:
    grant(db, 1, "CG-T", "testing")
    grant(db, 1, "CG-D", "donation")
    grant(db, 0, "CG-E", "contact_email", "--method", "online")


def test_grant_exits_track_the_coverage_gap(db_with_donor: Path) -> None:
    first = grant(db_with_donor, 1, "CG-T", "testing")
    assert fraction_at(first, "required_coverage") == "1/3"
    assert first["coverage_gaps"] == ["donation_missing", "contact_channel_missing"]
    assert first["coverage_gap"] is True and first["can_donate"] is False
    scopes = first["scopes"]
    assert isinstance(scopes, dict)
    assert scopes["testing"]["status"] == "active"  # type: ignore[index]
    assert scopes["testing"]["form_version"] == 4  # type: ignore[index]
    assert scopes["testing"]["expires_on"] == "2029-12-25"  # type: ignore[index]
    grant(db_with_donor, 1, "CG-D", "donation")
    last = grant(db_with_donor, 0, "CG-E", "contact_email", "--method", "online")
    assert fraction_at(last, "required_coverage") == "1"
    assert fraction_at(last, "scope_coverage") == "3/8"
    assert last["contact_channels"] == ["contact_email"]
    assert last["grant"]["method"] == "online"  # type: ignore[index]


def test_withdraw_optional_scope_stays_covered(db_with_donor: Path) -> None:
    covered(db_with_donor)
    grant(db_with_donor, 0, "CG-R", "research")
    payload = cli_json(db_with_donor, 0, "--actor", ACTOR, "consent", "withdraw", "D-1",
                       "--id", "CW-R", "--scope", "research", "--reason", "donor request",
                       "--at", "2027-02-01T09:00")
    assert payload["withdrawal_effects"] == ["stop_new_research_use",
                                             "exclude_from_future_extracts",
                                             "anonymised_aggregates_retained"]
    assert payload["coverage_gap"] is False


def test_withdraw_testing_suspends_and_exits_one(db_with_donor: Path) -> None:
    covered(db_with_donor)
    payload = cli_json(db_with_donor, 1, "--actor", ACTOR, "consent", "withdraw", "D-1",
                       "--id", "CW-T", "--scope", "testing", "--reason", "donor request",
                       "--at", "2027-02-01T09:00")
    assert payload["coverage_gaps"] == ["donation_suspended", "testing_withdrawn"]
    assert fraction_at(payload, "required_coverage") == "1/3"
    scopes = payload["scopes"]
    assert isinstance(scopes, dict)
    assert scopes["donation"]["reconsent_trigger"] == "prerequisite_consent_missing"  # type: ignore[index]
    assert "suspend_donation_consent" in payload["withdrawal_effects"]  # type: ignore[operator]


def test_summary_one_donor_and_aggregate(db_with_donor: Path) -> None:
    covered(db_with_donor)
    one = cli_json(db_with_donor, 0, "consent", "summary", "D-1", "--on", "2026-12-26")
    assert one["donor_id"] == "D-1" and fraction_at(one, "required_coverage") == "1"
    later = cli_json(db_with_donor, 1, "consent", "summary", "D-1", "--on", "2028-12-25")
    assert later["coverage_gaps"] == ["contact_channel_missing"]  # contact expired
    assert "renewal_after_expiry" in later["reconsent_triggers"]  # type: ignore[operator]
    whole = cli_json(db_with_donor, 0, "consent", "summary", "--on", "2026-12-26")
    assert whole["count"] == 1 and whole["fully_covered_donors"] == 1
    assert whole["gap_donors"] == [] and fraction_at(whole, "required_coverage") == "1"
    scope_coverage = whole["scope_coverage"]
    assert isinstance(scope_coverage, dict)
    assert scope_coverage["research"]["fraction"] == "0"  # type: ignore[index]
    text = cli_text(db_with_donor, 0, "consent", "summary", "--on", "2026-12-26")
    assert "fully covered 1" in text and "required coverage 1" in text


def test_summary_empty_unknown_and_text(db: Path) -> None:
    empty = cli_json(db, 0, "consent", "summary", "--on", "2026-12-26")
    assert empty["count"] == 0 and empty["required_coverage"] is None
    assert "no donors" in cli_text(db, 0, "consent", "summary")
    assert cli_json(db, 1, "consent", "summary", "D-9")["error"] == "donor_not_found"


def test_bad_input_exits_two(db_with_donor: Path) -> None:
    assert grant(db_with_donor, 2, "CG-1", "everything")["error"] == "unknown_consent_scope"
    assert grant(db_with_donor, 2, "CG-1", "donation", "--form-version", "3")["error"] == \
        "superseded_form_version"
    assert grant(db_with_donor, 2, "CG-1", "testing", "--method", "telepathy")["error"] == \
        "unknown_consent_method"
    assert_blank_actor(db_with_donor, "consent", "grant", "D-1", "--id", "CG-1",
                       "--scope", "testing", "--at", AT)
    assert_blank_actor(db_with_donor, "consent", "withdraw", "D-1", "--id", "CW-1",
                       "--scope", "testing", "--reason", "x", "--at", AT)


def test_conflicts_exit_one(db_with_donor: Path) -> None:
    assert grant(db_with_donor, 1, "CG-D", "donation")["error"] == \
        "prerequisite_consent_missing"
    grant(db_with_donor, 1, "CG-T", "testing")
    assert grant(db_with_donor, 1, "CG-T2", "testing")["error"] == "duplicate_active_consent"
    missing = cli_json(db_with_donor, 1, "--actor", ACTOR, "consent", "withdraw", "D-1",
                       "--id", "CW-1", "--scope", "research", "--reason", "x", "--at", AT)
    assert missing["error"] == "consent_not_active"


def test_role_verbs() -> None:
    assert is_mutation(["grant"], "consent") is True
    assert is_mutation(["withdraw"], "consent") is True
    assert is_mutation(["summary"], "consent") is False
