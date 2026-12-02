import json

import sync_email

MSGS = [
    {"id": "1", "date": "2026-11-04T21:30:00+00:00", "from": "Alex Morgan <l@agency.test>", "to": "me@x.com",
     "subject": "Canceled", "direction": "received", "body": "Role is no longer available.", "attachments": []},
    {"id": "2", "date": "2026-11-05T09:00:00+00:00", "from": "me@x.com", "to": "l@agency.test",
     "subject": "Re: Canceled", "direction": "sent", "body": "No worries!", "attachments": []},
]
SHEETS = {
    "Contacts!A2:H": [["C007", "Alex Morgan", "Initrode", "Recruiter", "Agency Recruiter", "", "2", "2026-11-05"]],
    "Roles!A2:E": [["2026-11-03", "Initrode", "TAM", "", "Interview scheduled"]],
    "Touches!A2:I": [["2026-10-31", "C007", "", "", "LinkedIn DM", "Message Sent", "", "", "Hey Alex"]],
}


def test_plan_sync_dry_run(monkeypatch):
    monkeypatch.setattr(sync_email.tools, "read_sheet", lambda r: json.dumps(SHEETS[r]))
    monkeypatch.setattr(sync_email.email_decisions, "decide", lambda *a, **k: {
        "counterpart_type": "Agency Recruiter", "title": "",
        "role_updates": [{"row": 2, "status": "Closed", "reason": "cancelled", "company": "Initrode", "role": "TAM", "was": "Interview scheduled"}],
        "new_roles": [],
        "touch_fixes": [{"row": 3, "action": "delete", "reason": "call cancelled"}],
    })
    SHEETS["Touches!A2:I"] = SHEETS["Touches!A2:I"] + [["2026-11-05", "C007", "", "", "Video Call", "Interview"]]
    plan = sync_email.plan_sync("l@agency.test", messages=MSGS)
    assert plan["contact_id"] == "C007"
    assert plan["contact"]["results"][0]["action"] == "updated"  # email filled in
    assert plan["touch_fixes"]["deletes"] == [3]
    assert len(plan["touches"]["ops"]) == 2
    assert all(op["row"] == 3 or op["row"] == 4 for op in plan["touches"]["ops"])  # numbered after the delete
    assert "Touches row 3: DELETE" in sync_email.describe(plan)
    assert plan["role_updates"][0]["status"] == "Closed"
    assert "Interview scheduled -> Closed" in sync_email.describe(plan)


def test_apply_roles_groups_by_status(monkeypatch):
    calls = []
    monkeypatch.setattr(sync_email.tools, "set_status", lambda rows, status, sheet: calls.append((rows, status, sheet)))
    sync_email.apply_roles({"role_updates": [{"row": 2, "status": "Closed"}, {"row": 7, "status": "Closed"}], "new_roles": []})
    assert calls == [([2, 7], "Closed", "Roles")]


def test_contact_addresses_skips_blank_and_repeats(monkeypatch):
    rows = [["C1", "A", "X", "", "", "a@x.com"], ["C2", "B", "Y", "", "", ""], ["C3", "C"], ["C4", "D", "Z", "", "", "A@X.com"], ["C5", "E", "W", "", "", "e@w.com"]]
    monkeypatch.setattr(sync_email.tools, "read_sheet", lambda r: json.dumps(rows))
    assert sync_email.contact_addresses() == ["a@x.com", "e@w.com"]


def test_sync_many_isolates_failures_and_writes_each_before_planning_the_next():
    log = []

    def plan_fn(address, company):
        log.append(("plan", address))
        if address == "bad@x.com":
            raise ValueError("No email found")
        return {"for": address}

    out = sync_email.sync_many(["a@x.com", "bad@x.com", "c@x.com"], apply=True, plan_fn=plan_fn, apply_fn=lambda p: log.append(("apply", p["for"])))
    assert [("plan", "a@x.com"), ("apply", "a@x.com"), ("plan", "bad@x.com"), ("plan", "c@x.com"), ("apply", "c@x.com")] == log
    assert out[1] == {"address": "bad@x.com", "error": "ValueError: No email found"}
    assert out[2]["plan"] == {"for": "c@x.com"}


def test_sync_many_dry_run_never_applies():
    out = sync_email.sync_many(["a@x.com"], plan_fn=lambda a, c: {"x": 1}, apply_fn=lambda p: 1 / 0)
    assert out == [{"address": "a@x.com", "plan": {"x": 1}}]


def _stub_sheets(monkeypatch, decision):
    monkeypatch.setattr(sync_email.tools, "read_sheet", lambda r: json.dumps(SHEETS[r]))
    calls = []

    def fake_decide(*a, **k):
        calls.append(1)
        return decision

    monkeypatch.setattr(sync_email.email_decisions, "decide", fake_decide)
    return calls


DECISION = {"counterpart_type": "", "title": "", "role_updates": [], "new_roles": [],
            "touch_fixes": [{"row": 3, "action": "delete", "reason": "call cancelled"}]}


def test_only_new_skips_before_calling_claude_when_everything_is_on_the_sheet(monkeypatch):
    calls = _stub_sheets(monkeypatch, DECISION)
    monkeypatch.setitem(SHEETS, "Touches!A2:I", [
        ["2026-11-04", "C007", "", "", "Email", "Message Received", "", "Canceled", "Role is no longer available."],
        ["2026-11-05", "C007", "", "", "Email", "Message Sent", "3", "Re: Canceled", "No worries!"],
    ])
    assert sync_email.plan_sync("l@agency.test", messages=MSGS, only_new=True) is None
    assert calls == []
    out = sync_email.sync_many(["l@agency.test"], plan_fn=lambda a, c, **k: None, apply_fn=lambda p: 1 / 0, apply=True, only_new=True)
    assert out == [{"address": "l@agency.test", "skipped": "no new email"}]


def test_no_deletes_holds_deletions_back(monkeypatch):
    _stub_sheets(monkeypatch, DECISION)
    monkeypatch.setitem(SHEETS, "Touches!A2:I", SHEETS["Touches!A2:I"][:1] + [["2026-11-05", "C007", "", "", "Video Call", "Interview"]])
    plan = sync_email.plan_sync("l@agency.test", messages=MSGS, allow_deletes=False)
    assert plan["touch_fixes"]["deletes"] == [] and plan["held_back"][0]["row"] == 3
    assert "DELETE held back" in sync_email.describe(plan)


def test_main_exit_code_is_1_when_any_contact_fails(monkeypatch, capsys):
    monkeypatch.setattr(sync_email, "contact_addresses", lambda: ["a@x.com", "b@x.com"])
    monkeypatch.setattr(sync_email, "plan_sync", lambda a, c, **k: (_ for _ in ()).throw(ValueError("boom")) if a == "b@x.com" else None)
    assert sync_email.main(["--all", "--only-new"]) == 1
    out = capsys.readouterr().out
    assert "a@x.com: skipped" in out and "FAILED: ValueError: boom" in out and "1 failed" in out


def test_main_exit_code_is_0_when_all_succeed(monkeypatch):
    monkeypatch.setattr(sync_email, "contact_addresses", lambda: ["a@x.com"])
    monkeypatch.setattr(sync_email, "plan_sync", lambda a, c, **k: None)
    assert sync_email.main(["--all", "--apply", "--only-new", "--no-deletes"]) == 0


NO_FIXES = {**DECISION, "touch_fixes": []}


def test_email_with_no_text_does_not_fail_the_contact(monkeypatch):
    _stub_sheets(monkeypatch, NO_FIXES)
    plan = sync_email.plan_sync("l@agency.test", messages=[{**MSGS[0], "body": ""}])
    assert plan["touches"]["ops"][0]["cells"][8] == "[No message text]"


def test_contact_who_never_replied_is_matched_and_keeps_the_name_on_the_sheet(monkeypatch):
    _stub_sheets(monkeypatch, NO_FIXES)
    names = []
    monkeypatch.setattr(sync_email.email_decisions, "decide", lambda messages, contact, *a, **k: names.append(contact["person"]) or NO_FIXES)
    monkeypatch.setitem(SHEETS, "Contacts!A2:H", [["C007", "Alex Morgan", "Initrode", "", "", "l@agency.test", "0", ""]])
    plan = sync_email.plan_sync("l@agency.test", messages=[MSGS[1]])
    assert plan["contact_id"] == "C007" and names == ["Alex Morgan"]
    assert plan["contact"]["new_rows"] == []


def test_corrected_email_row_stays_one_row_on_this_run_and_the_next(monkeypatch):
    fix = {"row": 3, "action": "update", "date": "2026-11-06", "reason": "wrong day"}
    calls = _stub_sheets(monkeypatch, {**DECISION, "touch_fixes": [fix]})
    monkeypatch.setitem(SHEETS, "Touches!A2:I", [
        ["2026-11-04", "C007", "", "", "Email", "Message Received", "", "Canceled", "Role is no longer available."],
        ["2026-11-05", "C007", "", "", "Email", "Message Sent", "", "Re: Canceled", "No worries!"],
    ])
    plan = sync_email.plan_sync("l@agency.test", messages=MSGS)
    assert plan["touch_fixes"]["updates"] == [{"row": 3, "cells": {"A": "2026-11-06"}}]
    assert plan["touches"]["ops"] == []

    monkeypatch.setitem(SHEETS, "Touches!A2:I", plan["touch_fixes"]["rows_after"])  # the sheet as that run left it
    assert sync_email.plan_sync("l@agency.test", messages=MSGS, only_new=True) is None
    assert len(calls) == 1  # the later run found nothing new, so no Claude call


def _no_mail_in_gmail(monkeypatch):
    monkeypatch.setattr(sync_email.gmail_client, "search_threads", lambda address, service=None: [])


def test_contact_with_no_mail_in_gmail_is_skipped_and_the_run_succeeds(monkeypatch, capsys):
    calls = _stub_sheets(monkeypatch, NO_FIXES)
    _no_mail_in_gmail(monkeypatch)
    monkeypatch.setitem(SHEETS, "Contacts!A2:H", [["C007", "Alex Morgan", "Initrode", "", "", "L@agency.test", "0", ""]])
    assert sync_email.main(["--all"]) == 0  # not tied to --only-new
    out = capsys.readouterr().out
    assert "L@agency.test: skipped (no email exchange in Gmail)" in out and "0 failed" in out
    assert calls == []


def test_address_on_contacts_is_matched_ignoring_case_when_there_is_no_mail(monkeypatch):
    _stub_sheets(monkeypatch, NO_FIXES)
    monkeypatch.setitem(SHEETS, "Contacts!A2:H", [["C007", "Alex Morgan", "Initrode", "", "", "L@agency.test", "0", ""]])
    assert sync_email.plan_sync("l@agency.test", messages=[]) == {"skipped": "no email exchange in Gmail"}


def test_address_not_on_contacts_with_no_mail_still_fails(monkeypatch, capsys):
    _stub_sheets(monkeypatch, NO_FIXES)
    _no_mail_in_gmail(monkeypatch)
    assert sync_email.main(["typo@agency.test"]) == 1
    assert "FAILED: ValueError: No email found with typo@agency.test" in capsys.readouterr().out


def test_na_in_the_email_column_is_not_treated_as_an_address(monkeypatch):
    rows = [["C001", "A", "X", "", "", "N/A"], ["C002", "B", "Y", "", "", "b@y.com"], ["C003", "C", "Z", "", "", "n/a"]]
    monkeypatch.setattr(sync_email.tools, "read_sheet", lambda rng: json.dumps(rows))
    assert sync_email.contact_addresses() == ["b@y.com"]
