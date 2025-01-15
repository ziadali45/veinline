"""Recruitment CLI surface: payloads, text, and exit codes."""

from __future__ import annotations

from pathlib import Path

from conftest import ACTOR, cli_json, cli_text, register_donor, run_cli


def add_campaign(db: Path, *extra: str) -> dict[str, object]:
    payload = cli_json(db, 0, "--actor", ACTOR, "recruitment", "campaign-add",
                       "--id", "CAMP-1", "--name", "Winter O- drive",
                       "--component-type", "red_cells", "--blood-group", "O-",
                       "--starts-on", "2027-01-04", "--ends-on", "2027-01-31",
                       "--goal-units", "2", *extra)
    campaign: dict[str, object] = payload["campaign"]  # type: ignore[assignment]
    return campaign


def activate(db: Path) -> None:
    cli_json(db, 0, "--actor", ACTOR, "recruitment", "campaign-status", "CAMP-1",
             "--status", "active")


def test_campaign_add_list_and_status(db: Path) -> None:
    campaign = add_campaign(db, "--antigen", "K", "--antigen", "c")
    assert campaign["status"] == "draft" and campaign["required_antigens"] == ["c", "K"]
    assert campaign["blood_group"] == "O-" and campaign["goal_units"] == 2
    listed = cli_json(db, 0, "recruitment", "campaigns")
    assert listed["count"] == 1
    assert cli_json(db, 0, "recruitment", "campaigns", "--status", "active")["count"] == 0
    text = cli_text(db, 0, "recruitment", "campaigns")
    assert "CAMP-1\tWinter O- drive\tdraft\tred_cells O- negative c,K" in text
    assert "goal 2" in text
    activate(db)
    done = cli_json(db, 0, "--actor", ACTOR, "recruitment", "campaign-status", "CAMP-1",
                    "--status", "completed")
    assert done["campaign"]["status"] == "completed"  # type: ignore[index]
    code, _ = run_cli(db, "--json", "--actor", ACTOR, "recruitment", "campaign-status",
                      "CAMP-1", "--status", "active")
    assert code == 1


def test_campaign_add_input_errors_exit_2(db: Path) -> None:
    code, text = run_cli(db, "--json", "--actor", ACTOR, "recruitment", "campaign-add",
                         "--id", "CAMP-1", "--name", "Drive", "--component-type", "plasma",
                         "--antigen", "K", "--starts-on", "2027-01-04",
                         "--ends-on", "2027-01-31", "--goal-units", "2")
    assert code == 2 and "antigen_target_not_red_cells" in text
    code, text = run_cli(db, "--json", "--actor", ACTOR, "recruitment", "campaign-add",
                         "--id", "CAMP-1", "--name", "Drive", "--component-type", "red_cells",
                         "--starts-on", "2027-02-01", "--ends-on", "2027-01-31",
                         "--goal-units", "2")
    assert code == 2 and "bad_campaign_window" in text
    code, _ = run_cli(db, "recruitment", "campaigns", "--status", "bogus")
    assert code == 2


def test_invite_respond_progress_flow(db_with_donor: Path) -> None:
    add_campaign(db_with_donor)
    activate(db_with_donor)
    candidates = cli_json(db_with_donor, 0, "recruitment", "candidates", "CAMP-1")
    assert candidates["count"] == 1
    assert candidates["candidates"][0]["donor_id"] == "D-1"  # type: ignore[index]
    invited = cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "invite",
                       "CAMP-1", "D-1", "--channel", "sms", "--at", "2027-01-05T09:30")
    invitation = invited["invitation"]
    assert invitation["status"] == "invited" and invitation["channel"] == "sms"  # type: ignore[index]
    short = cli_json(db_with_donor, 1, "recruitment", "progress", "CAMP-1")
    progress = short["progress"]
    assert progress["invited"] == 1 and progress["donated"] == 0  # type: ignore[index]
    assert progress["shortfall"] == 2 and progress["goal_met"] is False  # type: ignore[index]
    assert progress["response_rate"] == {  # type: ignore[index]
        "fraction": "0", "numerator": 0, "denominator": 1}
    for status, at in (("booked", "2027-01-05T11:00"), ("donated", "2027-01-09T10:00")):
        cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "respond",
                 "CAMP-1", "D-1", "--status", status, "--at", at)
    listed = cli_json(db_with_donor, 0, "recruitment", "invitations",
                      "--campaign", "CAMP-1", "--status", "donated")
    assert listed["count"] == 1
    text = cli_text(db_with_donor, 1, "recruitment", "progress", "CAMP-1")
    assert "donated 1/2" in text and "goal 1/2" in text and "response 1" in text


def test_progress_goal_met_exits_0(db_with_donor: Path) -> None:
    register_donor(db_with_donor, "D-2")
    payload = cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "campaign-add",
                       "--id", "CAMP-1", "--name", "Drive", "--component-type", "red_cells",
                       "--blood-group", "O-", "--starts-on", "2027-01-04",
                       "--ends-on", "2027-01-31", "--goal-units", "1")
    assert payload["campaign"]["goal_units"] == 1  # type: ignore[index]
    activate(db_with_donor)
    selected = cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "invite",
                        "CAMP-1", "--select", "2", "--at", "2027-01-05T09:30")
    assert selected["count"] == 2 and selected["requested"] == 2
    cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "respond",
             "CAMP-1", "D-1", "--status", "booked", "--at", "2027-01-05T11:00")
    cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "respond",
             "CAMP-1", "D-1", "--status", "donated", "--at", "2027-01-09T10:00")
    progress = cli_json(db_with_donor, 0, "recruitment", "progress", "CAMP-1")["progress"]
    assert progress["goal_met"] is True and progress["shortfall"] == 0  # type: ignore[index]
    assert progress["donation_rate"] == {  # type: ignore[index]
        "fraction": "1", "numerator": 1, "denominator": 1}


def invite(db: Path, *extra: str, expect: int = 0) -> dict[str, object]:
    return cli_json(db, expect, "--actor", ACTOR, "recruitment", "invite", "CAMP-1",
                    *extra, "--at", "2027-01-05T09:30")


def test_opt_out_blocks_invite_and_opt_in_restores(db_with_donor: Path) -> None:
    add_campaign(db_with_donor)
    activate(db_with_donor)
    out = cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "opt-out", "D-1",
                   "--at", "2027-01-02T09:00", "--notes", "asked at session")
    assert out["preference"]["opted_out"] is True  # type: ignore[index]
    assert cli_json(db_with_donor, 0, "recruitment", "candidates", "CAMP-1")["count"] == 0
    refused_payload = invite(db_with_donor, "D-1", expect=1)
    assert refused_payload["error"] == "donor_opted_out"
    back = cli_json(db_with_donor, 0, "--actor", ACTOR, "recruitment", "opt-in", "D-1",
                    "--channel", "post", "--at", "2027-01-03T09:00")
    assert back["preference"]["preferred_channel"] == "post"  # type: ignore[index]
    assert invite(db_with_donor, "D-1", "--channel", "sms", expect=1)["error"] == \
        "channel_not_preferred"
    invited = invite(db_with_donor, "D-1")
    assert invited["invitation"]["channel"] == "post"  # type: ignore[index]
    text = cli_text(db_with_donor, 0, "--actor", ACTOR, "recruitment", "opt-out", "D-1")
    assert "D-1\topted out\tpreferred channel post" in text


def test_select_shortfall_and_invite_target_errors(db_with_donor: Path) -> None:
    add_campaign(db_with_donor)
    activate(db_with_donor)
    short = invite(db_with_donor, "--select", "3", expect=1)
    assert short["requested"] == 3 and short["count"] == 1
    assert invite(db_with_donor, "D-1", "--select", "1", expect=2)["error"] == \
        "invite_target_ambiguous"
    assert invite(db_with_donor, expect=2)["error"] == "invite_target_required"
    assert "no recruitable donors" in cli_text(
        db_with_donor, 0, "recruitment", "candidates", "CAMP-1")
    assert cli_json(db_with_donor, 0, "recruitment", "invitations",
                    "--donor", "D-404")["count"] == 0


def test_viewer_reads_recruitment_but_cannot_mutate(db_with_donor: Path) -> None:
    add_campaign(db_with_donor)
    activate(db_with_donor)
    for name, role in (("admin-1", "admin"), ("auditor-1", "viewer")):
        cli_json(db_with_donor, 0, "--actor", "admin-1", "operator", "add",
                 "--actor-name", name, "--role", role)
    for verb in ("campaigns", "candidates", "invitations", "progress"):
        extra = ("CAMP-1",) if verb in ("candidates", "progress") else ()
        code, _ = run_cli(db_with_donor, "--actor", "auditor-1", "recruitment", verb, *extra)
        assert code in (0, 1), verb  # progress shortfall is 1, never permission
    for argv in (("invite", "CAMP-1", "D-1"), ("opt-out", "D-1"),
                 ("campaign-status", "CAMP-1", "--status", "cancelled")):
        payload = cli_json(db_with_donor, 1, "--actor", "auditor-1", "recruitment", *argv)
        assert payload["error"] == "permission_denied", argv
