from unittest.mock import MagicMock

import pytest

import contacts

#          ID      Person        Company    Title  Type                 Email
EXISTING = [
    ["C001", "Jordan Miles", "Globex", "Talent", "In-House Recruiter", ""],
    ["C009", "Kim N", "Initech", "", "", "kim@initech.test"],
]

def plan(entries, existing=EXISTING):
    return contacts.plan_contact_upserts(existing, entries)

def test_new_contact_gets_next_id_and_formulas_for_its_row():
    p = plan([{"person": "Dana Reyes", "company": "Examplehire", "email": "dana@examplehire.test"}])
    assert p["results"][0]["contact_id"] == "C010" and p["results"][0]["action"] == "created"
    new = p["new_rows"][0]
    assert new["row"] == 4
    assert new["cells"][6] == '=COUNTIFS(Touches!$B$2:$B,A4,Touches!$F$2:$F,"Message Sent")'
    assert new["cells"][7] == "=MAXIFS(Touches!$A$2:$A,Touches!$B$2:$B,A4)"

def test_match_by_email_fills_only_blank_cells():
    p = plan([{"person": "K. Novak", "email": "KIM@initech.test", "title": "Recruiter", "counterpart_type": "In-House Recruiter"}])
    r = p["results"][0]
    assert (r["contact_id"], r["action"]) == ("C009", "updated")
    assert p["updates"] == {3: {"D": "Recruiter", "E": "In-House Recruiter"}}
    assert p["new_rows"] == []

def test_match_by_person_and_company_when_no_email_on_sheet():
    p = plan([{"person": "jordan  miles", "company": "GLOBEX", "email": "jordan@globex.test"}])
    assert p["results"][0]["contact_id"] == "C001" and p["updates"] == {2: {"F": "jordan@globex.test"}}

def test_existing_value_is_never_overwritten_but_reported():
    p = plan([{"person": "Jordan Miles", "company": "Globex", "title": "CEO"}])
    r = p["results"][0]
    assert r["action"] == "unchanged" and p["updates"] == {}
    assert r["conflicts"] == [{"field": "title", "sheet": "Talent", "new": "CEO"}]

def test_same_contact_twice_in_a_batch_is_created_once():
    e = {"person": "Dana", "company": "Examplehire", "email": "r@t.co"}
    p = plan([e, {**e, "title": "Consultant"}])
    assert [r["action"] for r in p["results"]] == ["created", "updated"]
    assert p["results"][0]["contact_id"] == p["results"][1]["contact_id"] == "C010"
    assert len(p["new_rows"]) == 1 and p["updates"] == {4: {"D": "Consultant"}}

def test_guess_is_reported_only_when_it_was_used():
    g = {"person": "Dana", "company": "Examplehire", "email": "r@t.co", "guessed": ["company"]}
    assert plan([g])["results"][0]["guessed"] == ["company"]
    filled = plan([{"person": "Kim N", "company": "Initech", "email": "kim@initech.test", "title": "x", "guessed": ["company"]}])
    assert filled["results"][0]["guessed"] == []

def test_empty_sheet_starts_at_c001_on_row_2():
    p = plan([{"person": "A", "email": "a@b.co"}], existing=[])
    assert p["results"][0]["contact_id"] == "C001" and p["new_rows"][0]["row"] == 2

@pytest.mark.parametrize("bad", [{"person": ""}, {"company": "", "email": ""}, {"counterpart_type": "Wizard"}])
def test_bad_entries_raise(bad):
    with pytest.raises(ValueError):
        plan([{"person": "A", "company": "B", "email": "a@b.co", **bad}])

def test_formula_like_text_is_stored_literally():
    p = plan([{"person": "=EVIL()", "company": "X"}])
    assert p["new_rows"][0]["cells"][1] == "'=EVIL()"

def test_apply_batches_updates_then_writes_new_rows_at_their_row(monkeypatch):
    monkeypatch.setenv("SPREADSHEET_ID", "sid")
    svc = MagicMock()
    contacts.apply_plan({"updates": {3: {"D": "x", "E": "y"}}, "new_rows": [{"row": 4, "cells": ["C010"]}]}, svc)
    v = svc.spreadsheets.return_value.values.return_value
    assert [d["range"] for d in v.batchUpdate.call_args.kwargs["body"]["data"]] == ["Contacts!D3", "Contacts!E3"]
    assert v.update.call_args.kwargs["range"] == "Contacts!A4:H4"

def test_guess_company_and_entry_from_gmail():
    assert contacts.guess_company("dana@examplehire.test") == "Examplehire"
    assert contacts.guess_company("sam@gmail.com") == ""
    msgs = [{"from": "Sam <sam@x.test>"}, {"from": "Dana Reyes <Dana.Reyes@examplehire.test>"}]
    e = contacts.entry_from_gmail("dana.reyes@examplehire.test", msgs)
    assert (e["person"], e["company"], e["guessed"]) == ("Dana Reyes", "Examplehire", ["company"])
    assert contacts.entry_from_gmail("dana.reyes@examplehire.test", msgs, company="Examplehire Inc")["guessed"] == []

def test_name_comes_from_the_to_or_cc_header_when_they_never_replied():
    to = [{"from": "Sam <sam@x.test>", "to": "Bo <bo@x.test>, Dana Reyes <dana@examplehire.test>", "cc": ""}]
    cc = [{"from": "Sam <sam@x.test>", "to": "Bo <bo@x.test>", "cc": "Dana Reyes <dana@examplehire.test>"}]
    for msgs in (to, cc):
        e = contacts.entry_from_gmail("dana@examplehire.test", msgs)
        assert e["person"] == "Dana Reyes" and e["guessed"] == ["company"]

def test_name_is_guessed_from_the_address_when_no_header_has_one():
    msgs = [{"from": "sam@x.test", "to": "dana.reyes@examplehire.test", "cc": ""}]
    e = contacts.entry_from_gmail("dana.reyes@examplehire.test", msgs)
    assert e["person"] == "Dana Reyes" and e["guessed"] == ["person", "company"]

def test_an_address_used_as_a_display_name_is_not_a_name():
    msgs = [{"from": "sam@x.test", "to": '"dreyes@examplehire.test" <dreyes@examplehire.test>', "cc": ""}]
    assert contacts.entry_from_gmail("dreyes@examplehire.test", msgs)["person"] == "Dreyes"

def test_known_name_beats_anything_in_the_mail():
    msgs = [{"from": "R P <dana@examplehire.test>", "to": "sam@x.test", "cc": ""}]
    e = contacts.entry_from_gmail("dana@examplehire.test", msgs, known_name="Dana Reyes")
    assert e["person"] == "Dana Reyes" and "person" not in e["guessed"]

def test_name_on_sheet_is_found_by_email_ignoring_case():
    rows = [["C1", "Short Row"], ["C2", "Dana Reyes", "Examplehire", "", "", "Dana@Examplehire.test", "1", ""]]
    assert contacts.name_on_sheet(rows, "dana@examplehire.test") == "Dana Reyes"
    assert contacts.name_on_sheet(rows, "other@examplehire.test") == ""

def test_a_malformed_address_on_another_message_does_not_hide_the_name():
    msgs = [{"from": "sam@x.test", "to": "a@b@c.co", "cc": ""}, {"from": "sam@x.test", "to": "Dana Reyes <dana@examplehire.test>", "cc": ""}]
    assert contacts.entry_from_gmail("dana@examplehire.test", msgs)["person"] == "Dana Reyes"
