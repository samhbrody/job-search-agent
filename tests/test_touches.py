from unittest.mock import MagicMock

import pytest

import touches

def row(date, cid, entry_type, message="m"):
    return [date, cid, "", "", "Email", entry_type, "", "", message]

def entry(date, cid="C010", entry_type="sent", message="new", **kw):
    return {"date": date, "contact_id": cid, "channel": "Email", "entry_type": entry_type, "message": message, **kw}

EXISTING = [
    row("2026-10-07", "C001", "Message Sent", "a"),
    row("2026-10-30", "C008", "Message Sent", "b"),
]

def test_new_contact_is_appended_with_formulas_for_its_own_row():
    op = touches.plan_touch_writes(EXISTING, [entry("2026-09-16")])["ops"][0]
    assert op["row"] == 4 and op["insert"] is False
    c = op["cells"]
    assert c[5] == "Message Sent" and c[0] == "2026-09-16"
    assert "$B4" in c[2] and "Contacts!$A$2:$C,2" in c[2] and "Contacts!$A$2:$C,3" in c[3]
    assert c[6] == '=IF(F4="Message Sent",COUNTIFS($B$2:B4,B4,$F$2:F4,"Message Sent"),"")'

def test_existing_contact_inserts_after_its_last_row_on_or_before_date():
    existing = [row("2026-09-16", "C010", "Message Sent"), row("2026-11-05", "C010", "Message Sent"), row("2026-10-30", "C008", "Message Sent")]
    op = touches.plan_touch_writes(existing, [entry("2026-09-17")])["ops"][0]
    assert (op["row"], op["insert"]) == (3, True)

def test_entry_older_than_whole_block_goes_before_it():
    existing = [row("2026-10-07", "C001", "Message Sent"), row("2026-09-20", "C010", "Message Sent")]
    op = touches.plan_touch_writes(existing, [entry("2026-09-01")])["ops"][0]
    assert (op["row"], op["insert"]) == (3, True)

def test_latest_entry_for_last_block_appends():
    existing = [row("2026-09-16", "C010", "Message Sent")]
    op = touches.plan_touch_writes(existing, [entry("2026-11-05")])["ops"][0]
    assert (op["row"], op["insert"]) == (3, False)

def test_same_day_entries_keep_their_given_order():
    ops = touches.plan_touch_writes([], [entry("2026-09-17", message="one"), entry("2026-09-17", message="two", entry_type="received")])["ops"]
    assert [o["row"] for o in ops] == [2, 3]

def test_later_ops_account_for_earlier_inserts():
    existing = [row("2026-09-16", "C010", "Message Sent"), row("2026-11-05", "C010", "Message Sent")]
    ops = touches.plan_touch_writes(existing, [entry("2026-09-17", message="x"), entry("2026-09-18", message="y")])["ops"]
    assert [o["row"] for o in ops] == [3, 4]

def test_duplicates_are_skipped_even_within_one_batch():
    existing = [row("2026-09-16", "C010", "Message Sent", "Hi  Dana")]
    plan = touches.plan_touch_writes(existing, [entry("2026-09-16", message="hi dana"), entry("2026-09-20", message="z"), entry("2026-09-20", message="z")])
    assert len(plan["ops"]) == 1 and len(plan["skipped"]) == 2

def test_formula_like_text_is_stored_literally():
    c = touches.plan_touch_writes([], [entry("2026-09-16", message="=SUM(1)", subject="-x")])["ops"][0]["cells"]
    assert c[8] == "'=SUM(1)" and c[7] == "'-x"

@pytest.mark.parametrize("bad", [{"date": "09/16/2026"}, {"entry_type": "draft"}, {"message": " "}, {"contact_id": ""}])
def test_bad_entries_raise(bad):
    with pytest.raises(ValueError):
        touches.plan_touch_writes([], [{**entry("2026-09-16"), **bad}])

def test_apply_inserts_a_row_before_writing_it(monkeypatch):
    monkeypatch.setenv("SPREADSHEET_ID", "sid")
    monkeypatch.setattr(touches.tools, "_sheet_id", lambda s: 7)
    svc = MagicMock()
    touches.apply_ops([{"row": 5, "insert": True, "cells": ["x"]}, {"row": 9, "insert": False, "cells": ["y"]}], svc)
    batch = svc.spreadsheets.return_value.batchUpdate.call_args.kwargs
    assert batch["body"]["requests"][0]["insertDimension"]["range"] == {"sheetId": 7, "dimension": "ROWS", "startIndex": 4, "endIndex": 5}
    assert svc.spreadsheets.return_value.batchUpdate.call_count == 1
    ranges = [c.kwargs["range"] for c in svc.spreadsheets.return_value.values.return_value.update.call_args_list]
    assert ranges == ["Touches!A5:I5", "Touches!A9:I9"]

def test_entries_from_gmail_maps_direction_date_and_attachments():
    msgs = [{"date": "2026-09-17T15:21:30+02:00", "direction": "sent", "subject": "Re: x", "body": "Hi", "attachments": ["Sam Brody Resume.pdf", "cert.pdf"]}]
    e = touches.entries_from_gmail("C010", msgs)[0]
    assert e["date"] == "2026-09-17" and e["entry_type"] == "sent"
    assert e["message"] == "Hi\n[Attached Resume]\n[Attached: cert.pdf]"
    assert touches.clean_entry(e)["entry_type"] == "Message Sent"


def test_duplicate_check_ignores_smart_quotes():
    existing = [row("2026-09-17", "C010", "Message Received", "I'll keep you posted!")]
    plan = touches.plan_touch_writes(existing, [entry("2026-09-17", entry_type="received", message="I\u2019ll keep you posted!")])
    assert plan["ops"] == [] and len(plan["skipped"]) == 1


def test_duplicate_check_tolerates_trimmed_signature_but_not_a_different_message():
    existing = [row("2026-09-17", "C010", "Message Received", "Thanks, I will keep you posted about the role and next steps for you. Dana")]
    same = "Thanks, I will keep you posted about the role and next steps for you. Dana\nRecruitment Consultant LinkedIn"
    other = "Quick question about your availability for a call this week, are you free on Thursday?"
    plan = touches.plan_touch_writes(existing, [entry("2026-09-17", entry_type="received", message=same), entry("2026-09-17", entry_type="received", message=other)])
    assert len(plan["ops"]) == 1 and len(plan["skipped"]) == 1


ROWS = [
    ["2026-10-31", "C007", "", "", "LinkedIn DM", "Message Sent", "", "", "Hey"],
    ["2026-11-05", "C007", "", "", "Video Call", "Interview"],
    ["2026-10-30", "C008", "", "", "LinkedIn DM", "Message Received", "", "", "Hi"],
]


def test_fixes_only_touch_the_contacts_own_rows():
    plan = touches.plan_touch_fixes(ROWS, "C007", [
        {"row": 3, "action": "delete"},                             # the cancelled interview
        {"row": 4, "action": "delete"},                             # C008's row: rejected
        {"row": 2, "action": "update", "date": "2026-11-01"},
        {"row": 2, "action": "update", "entry_type": "Bogus"},      # invalid: rejected
        {"row": 2, "action": "update"},                             # nothing to change: rejected
        {"row": 3, "action": "delete"},                             # repeat: rejected
    ])
    assert plan["deletes"] == [3]
    assert plan["updates"] == [{"row": 2, "cells": {"A": "2026-11-01"}}]
    assert len(plan["rejected"]) == 4
    assert [r[1] for r in plan["rows_after"]] == ["C007", "C008"]
    assert plan["rows_after"][0][0] == "2026-11-01"


def test_new_rows_are_planned_against_the_rows_left_after_fixes():
    fixes = touches.plan_touch_fixes(ROWS, "C007", [{"row": 3, "action": "delete"}])
    entry = {"date": "2026-11-05", "contact_id": "C007", "channel": "Email", "entry_type": "sent", "message": "ok"}
    op = touches.plan_touch_writes(fixes["rows_after"], [entry])["ops"][0]
    assert op["row"] == 3 and op["insert"]  # right after C007's last remaining row


def test_apply_fixes_updates_first_then_deletes_bottom_up(monkeypatch):
    monkeypatch.setenv("SPREADSHEET_ID", "x")
    monkeypatch.setattr(touches.tools, "_sheet_id", lambda s: 7)
    calls = []

    class Svc:
        def spreadsheets(self): return self
        def values(self): return self
        def batchUpdate(self, **kw):
            calls.append(kw["body"])
            return self
        def execute(self): return {}

    touches.apply_fixes({"updates": [{"row": 2, "cells": {"A": "2026-11-01"}}], "deletes": [3, 9]}, Svc())
    assert calls[0]["data"] == [{"range": "Touches!A2", "values": [["2026-11-01"]]}]
    assert [r["deleteDimension"]["range"]["startIndex"] for r in calls[1]["requests"]] == [8, 2]


def test_email_with_no_text_is_recorded_rather_than_rejected():
    msgs = [{"date": "2026-09-17T15:21:30+02:00", "direction": "received", "subject": "Invite", "body": "", "attachments": []}]
    e = touches.entries_from_gmail("C010", msgs)[0]
    assert touches.clean_entry(e)["message"] == "[No message text]"


NOTE = "Hi Dana, about the Solutions Engineer role"


def test_email_row_with_a_corrected_date_is_not_added_again():
    existing = [row("2026-09-18", "C010", "Message Sent", NOTE)]
    plan = touches.plan_touch_writes(existing, [entry("2026-09-17", message=NOTE)])
    assert plan["ops"] == [] and len(plan["skipped"]) == 1


def test_email_row_with_a_corrected_entry_type_is_not_added_again():
    existing = [row("2026-09-17", "C010", "Interview", NOTE)]
    plan = touches.plan_touch_writes(existing, [entry("2026-09-17", message=NOTE)])
    assert plan["ops"] == [] and len(plan["skipped"]) == 1


def test_same_text_on_another_channel_is_a_separate_touch():
    existing = [["2026-09-10", "C010", "", "", "LinkedIn DM", "Message Sent", "", "", NOTE]]
    assert len(touches.plan_touch_writes(existing, [entry("2026-09-17", message=NOTE)])["ops"]) == 1


def test_same_text_sent_on_a_second_day_is_a_separate_touch():
    existing = [row("2026-09-17", "C010", "Message Sent", NOTE)]
    ops = touches.plan_touch_writes(existing, [entry("2026-09-17", message=NOTE), entry("2026-09-20", message=NOTE)])["ops"]
    assert [op["cells"][0] for op in ops] == ["2026-09-20"]


def test_two_new_emails_with_the_same_text_are_both_added():
    ops = touches.plan_touch_writes([], [entry("2026-09-17", message=NOTE), entry("2026-09-20", message=NOTE)])["ops"]
    assert [op["cells"][0] for op in ops] == ["2026-09-17", "2026-09-20"]


def test_each_corrected_row_stands_in_for_only_one_email():
    existing = [row("2026-09-30", "C010", "Message Sent", NOTE)]
    ops = touches.plan_touch_writes(existing, [entry("2026-09-17", message=NOTE), entry("2026-09-20", message=NOTE)])["ops"]
    assert [op["cells"][0] for op in ops] == ["2026-09-20"]


def test_fixed_dates_are_entered_as_dates_so_last_touch_can_see_them(monkeypatch):
    monkeypatch.setenv("SPREADSHEET_ID", "x")
    svc = MagicMock()
    touches.apply_fixes({"updates": [{"row": 2, "cells": {"A": "2026-11-01"}}], "deletes": []}, svc)
    body = svc.spreadsheets.return_value.values.return_value.batchUpdate.call_args.kwargs["body"]
    assert body["valueInputOption"] == "USER_ENTERED"


def test_fixed_channel_is_stored_literally():
    plan = touches.plan_touch_fixes(ROWS, "C007", [{"row": 2, "action": "update", "channel": "=EVIL()"}])
    assert plan["updates"] == [{"row": 2, "cells": {"E": "'=EVIL()"}}]
