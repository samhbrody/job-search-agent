from curl_cffi import CurlError

import counterpart


def fake(text):
    return lambda url: text


def test_founder_and_manager_titles_need_no_website():
    assert counterpart.classify("Co-Founder & CEO", "", fake("")) == "Founder/CEO"
    assert counterpart.classify("Head of Engineering", "", fake("")) == "Hiring Manager"


def test_recruiter_at_agency_site():
    page = "We headhunt talent for our clients. Executive search and placement."
    assert counterpart.classify("Recruiter", "https://a.test", fake(page)) == "Agency Recruiter"


def test_recruiter_at_product_company_site():
    page = "Book a demo. See pricing. Trusted by customers on our platform."
    assert counterpart.classify("Talent Acquisition Partner", "https://b.test", fake(page)) == "In-House Recruiter"


def test_tied_or_empty_signals_return_blank():
    assert counterpart.classify("Recruiter", "https://c.test", fake("hello")) == ""
    assert counterpart.classify("Recruiter", "", fake("")) == ""


def test_untitled_role_returns_blank():
    assert counterpart.classify("Software Engineer", "https://d.test", fake("pricing")) == ""


def test_title_words_match_whole_words_only():
    # "ceo" inside "Geoffrey" and "vp" inside another word must not trigger
    assert counterpart.title_category("Sourcer, Ceotech Group") == "recruiter"
    assert counterpart.title_category("Svp") == ""


def test_fill_only_blank_cells(monkeypatch):
    rows = [
        ["C001", "p1", "Acme", "Recruiter", ""],
        ["C002", "p2", "Acme", "Recruiter", "Hiring Manager"],  # already set: keep
        ["C003", "p3", "Acme", "Software Engineer"],  # short row, undecidable
    ]
    written = {}

    class FakeService:
        def spreadsheets(self): return self
        def values(self): return self
        def batchUpdate(self, spreadsheetId, body):
            written.update({d["range"]: d["values"][0][0] for d in body["data"]})
            return self
        def execute(self): return {}

    monkeypatch.setenv("SPREADSHEET_ID", "x")
    monkeypatch.setattr(counterpart.tools, "read_sheet", lambda r: __import__("json").dumps(rows))
    monkeypatch.setattr(counterpart.tools, "_sheets_service", lambda: FakeService())
    monkeypatch.setattr(counterpart, "company_websites", lambda: {"acme": "https://acme.test"})
    monkeypatch.setattr(counterpart, "fetch_text", lambda url: "book a demo, pricing")

    assert counterpart.fill_counterpart_types() == {2: "In-House Recruiter"}
    assert written == {"'Contacts'!E2": "In-House Recruiter"}


def test_a_dead_website_leaves_that_cell_blank_and_the_rest_still_write(monkeypatch):
    rows = [
        ["C001", "p1", "Dead", "Recruiter", ""],
        ["C002", "p2", "Dead", "Talent Partner", ""],
        ["C003", "p3", "Live", "Recruiter", ""],
    ]
    written, tried = {}, []

    class Page:
        status_code = 200
        text = "book a demo, pricing"

    def get(url, **kw):
        tried.append(url)
        if url == "https://dead.test":
            raise CurlError("Could not resolve host")
        return Page()

    class FakeService:
        def spreadsheets(self): return self
        def values(self): return self
        def batchUpdate(self, spreadsheetId, body):
            written.update({d["range"]: d["values"][0][0] for d in body["data"]})
            return self
        def execute(self): return {}

    monkeypatch.setenv("SPREADSHEET_ID", "x")
    monkeypatch.setattr(counterpart.tools, "read_sheet", lambda r: __import__("json").dumps(rows))
    monkeypatch.setattr(counterpart.tools, "_sheets_service", lambda: FakeService())
    monkeypatch.setattr(counterpart, "company_websites", lambda: {"dead": "https://dead.test", "live": "https://live.test"})
    monkeypatch.setattr(counterpart.cffi_requests, "get", get)

    assert counterpart.fill_counterpart_types() == {4: "In-House Recruiter"}
    assert written == {"'Contacts'!E4": "In-House Recruiter"}
    assert tried == ["https://dead.test", "https://live.test"]  # two rows, one attempt at the dead site
