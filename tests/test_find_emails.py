import json
from unittest.mock import MagicMock

import find_emails
import tools

CONTACTS = [
    {"row": 5, "date": "2026-10-29", "company": "Acme", "person": "Ann Lee"},
    {"row": 9, "date": "2026-10-30", "company": "Beta", "person": "Bob Ray"},
]
FOUND = {"email": "a@acme.com", "email_type": "published", "source_url": "https://acme.com", "confidence": "high"}


def test_each_contact_is_sent_by_name_and_company_and_merged_with_the_result():
    calls = []

    def finder(person, company):
        calls.append((person, company))
        return FOUND

    out = find_emails.find_emails_for_unaccepted(CONTACTS, finder)
    assert calls == [("Ann Lee", "Acme"), ("Bob Ray", "Beta")]
    assert out[0] == {**CONTACTS[0], **FOUND}


def test_one_failure_does_not_lose_the_others():
    def finder(person, company):
        if person == "Ann Lee":
            raise RuntimeError("boom")
        return FOUND

    out = find_emails.find_emails_for_unaccepted(CONTACTS, finder)
    assert out[0] == {**CONTACTS[0], "error": "boom"}
    assert out[1]["email"] == "a@acme.com"


def test_no_contacts_means_no_calls():
    assert find_emails.find_emails_for_unaccepted([], lambda p, c: 1 / 0) == []


ROWS = [
    ["C001", "Ann Lee", "Acme", "Recruiter", "", "", "2", "2026-10-29"],
    ["C002", "Bob Ray", "Beta", "CEO", "", "old@beta.com"],
]


def _res(person, company, email="x@y.com", **kw):
    return {"person": person, "company": company, "email": email, "email_type": "published", **kw}


def _write(monkeypatch, results):
    svc = MagicMock()
    monkeypatch.setenv("SPREADSHEET_ID", "SHEET")
    monkeypatch.setattr(tools, "read_sheet", lambda rng: json.dumps(ROWS))
    monkeypatch.setattr(tools, "_sheets_service", lambda: svc)
    written = find_emails.write_emails_to_contacts(results)
    return written, svc.spreadsheets.return_value.values.return_value


def test_email_goes_into_the_matching_contact_row(monkeypatch):
    _, values = _write(monkeypatch, [_res(" ann  LEE", "acme")])
    assert values.batchUpdate.call_args.kwargs["body"]["data"] == [{"range": "Contacts!F2", "values": [["x@y.com"]]}]
    values.update.assert_not_called()


def test_existing_email_is_kept_and_the_difference_reported(monkeypatch):
    written, values = _write(monkeypatch, [_res("Bob Ray", "Beta")])
    values.batchUpdate.assert_not_called()
    assert written[0]["conflicts"] == [{"field": "email", "sheet": "old@beta.com", "new": "x@y.com"}]


def test_unknown_person_gets_the_next_id_and_the_contacts_formulas(monkeypatch):
    _, values = _write(monkeypatch, [_res("Cy Dee", "Gamma", "c@g.com")])
    update = values.update.call_args.kwargs
    assert update["range"] == "Contacts!A4:H4"
    assert update["body"]["values"] == [[
        "C003", "Cy Dee", "Gamma", "", "", "c@g.com",
        '=COUNTIFS(Touches!$B$2:$B,A4,Touches!$F$2:$F,"Message Sent")',
        "=MAXIFS(Touches!$A$2:$A,Touches!$B$2:$B,A4)",
    ]]


def test_errors_and_missing_emails_write_nothing(monkeypatch):
    results = [_res("Ann Lee", "Acme", error="boom"), _res("Cy Dee", "Gamma", ""), _res("Di E", "Z", email_type="not_found")]
    written, values = _write(monkeypatch, results)
    assert written == []
    values.batchUpdate.assert_not_called()
    values.update.assert_not_called()


def test_same_new_person_twice_adds_one_row(monkeypatch):
    _, values = _write(monkeypatch, [_res("Cy Dee", "Gamma", "c@g.com"), _res(" cy dee", "GAMMA", "other@g.com")])
    assert values.update.call_count == 1
    assert values.update.call_args.kwargs["body"]["values"][0][5] == "c@g.com"


SHEET = [
    ["C001", "Ann Lee", "Acme", "Recruiter", "", "ann@acme.com"],
    ["C002", "Bob Ray", "Beta", "CEO", "", "   "],
]


def test_contact_with_an_email_on_the_sheet_is_dropped_however_it_is_typed():
    assert find_emails.missing_email([{"person": " ann  LEE", "company": "acme"}], SHEET) == []


def test_contact_with_a_blank_email_cell_is_kept():
    bob = {"person": "Bob Ray", "company": "Beta"}
    assert find_emails.missing_email([bob], SHEET) == [bob]


def test_row_too_short_to_reach_the_email_column_counts_as_blank():
    bob = {"person": "Bob Ray", "company": "Beta"}
    assert find_emails.missing_email([bob], [["C002", "Bob Ray", "Beta"]]) == [bob]


def test_contact_not_on_the_sheet_is_kept():
    cy = {"person": "Cy Dee", "company": "Gamma"}
    assert find_emails.missing_email([cy], SHEET) == [cy]


def test_same_name_at_another_company_is_kept():
    other = {"person": "Ann Lee", "company": "Gamma"}
    assert find_emails.missing_email([other], SHEET) == [other]


def test_default_run_only_pays_for_contacts_with_no_email(monkeypatch):
    monkeypatch.setattr(find_emails.connections, "list_unaccepted", lambda: [
        {"company": "Acme", "person": "Ann Lee"},
        {"company": "Beta", "person": "Bob Ray"},
    ])
    monkeypatch.setattr(tools, "read_sheet", lambda rng: json.dumps(SHEET))
    calls = []

    def finder(person, company):
        calls.append(person)
        return FOUND

    find_emails.find_emails_for_unaccepted(finder=finder)
    assert calls == ["Bob Ray"]


def test_contact_marked_na_is_not_looked_up():
    assert find_emails.missing_email(
        [{"person": "Dee Fox", "company": "Delta"}],
        [["C003", "Dee Fox", "Delta", "", "", "N/A"]],
    ) == []
