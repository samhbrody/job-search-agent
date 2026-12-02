import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import tools


class FakeResponse:
    """Stands in for a curl_cffi response: just a status code and a body."""

    def __init__(self, html, status_code=200):
        self.status_code = status_code
        self.text = html


def check(html, expected, status_code=200):
    with patch("tools.cffi_requests.get", return_value=FakeResponse(html, status_code)):
        return json.loads(tools.check_url("https://x.test/job", expected))


def test_title_matches_ignoring_case_spacing_and_company_suffix():
    html = '<meta property="og:title" content="Deployed Engineer @ Hooli">'
    assert check(html, "  deployed   ENGINEER ")["title_match"] is True


def test_title_mismatch():
    html = '<meta property="og:title" content="Deployed Engineer">'
    assert check(html, "Product Manager")["title_match"] is False


def test_falls_back_to_title_tag_without_og_title():
    result = check("<html><title>Data Analyst</title></html>", "Data Analyst")
    assert result["found_title"] == "Data Analyst"
    assert result["title_match"] is True


def test_404_is_not_ok_and_title_is_not_read_from_the_error_page():
    result = check("<html><title>Page not found</title></html>", "Anything", status_code=404)
    assert result["ok"] is False
    assert result["found_title"] is None
    assert result["title_match"] is None


def test_rows_without_links_flags_only_no_roles_rows_with_no_link():
    rows = [
        ["d", "A", "No Roles"],  # row 2: no link -> flag
        ["d", "B", " no  relevant ROLES "],  # row 3: messy casing/spacing -> flag
        ["d", "C", "No Roles"],  # row 4: has a link -> skip
        ["d", "D", "Forward Deployed Engineer"],  # row 5: a real role -> skip
        ["d", "E"],  # row 6: no Role cell -> skip
    ]
    assert tools.rows_without_links(rows, linked_rows={4}) == [2, 3]


def test_should_check_only_blank_not_contacted_and_contacted():
    for status in ["", "  ", "Contacted", "not  CONTACTED", "Not contacted"]:
        assert tools.should_check(status) is True, status
    for status in ["Closed", "Interview scheduled", "Follow-up due"]:
        assert tools.should_check(status) is False, status


def test_rows_with_blank_status_needs_a_company_and_a_blank_status():
    rows = [
        ["d", "A", "Role", "", ""],  # row 2: blank status -> fill
        ["d", "B", "Role"],  # row 3: no status cell at all -> fill
        ["d", "C", "Role", "", "Contacted"],  # row 4: has a status -> skip
        ["d", "D", "Role", "", "   "],  # row 5: whitespace-only status -> fill
        ["", "", "", "", ""],  # row 6: empty row (no company) -> skip
    ]
    assert tools.rows_with_blank_status(rows) == [2, 3, 5]


@pytest.fixture
def sheets(monkeypatch):
    svc = MagicMock()
    monkeypatch.setenv("SPREADSHEET_ID", "x")
    monkeypatch.setattr(tools, "_sheets_service", lambda: svc)
    return svc


def test_set_status_writes_to_the_roles_tab_by_default(sheets):
    tools.set_status([5])
    data = sheets.spreadsheets.return_value.values.return_value.batchUpdate.call_args.kwargs["body"]["data"]
    assert data == [{"range": "'Roles'!E5", "values": [["Not contacted"]]}]


def test_fill_blank_statuses_reads_and_writes_the_roles_tab(sheets, monkeypatch):
    reads = []
    monkeypatch.setattr(tools, "read_sheet", lambda r: reads.append(r) or json.dumps([["", "Acme", "TAM", "", ""]]))
    assert tools.fill_blank_statuses() == [2]
    assert reads == ["Roles!A2:E"]
    data = sheets.spreadsheets.return_value.values.return_value.batchUpdate.call_args.kwargs["body"]["data"]
    assert data[0]["range"] == "'Roles'!E2"


def test_read_statuses_reads_the_roles_tab(monkeypatch):
    reads = []
    monkeypatch.setattr(tools, "read_sheet", lambda r: reads.append(r) or json.dumps([["Closed"], []]))
    assert tools.read_statuses() == {2: "Closed", 3: ""}
    assert reads == ["Roles!E2:E"]


def test_mark_no_link_rows_reads_and_marks_the_roles_tab(monkeypatch):
    reads, marked = [], []
    monkeypatch.setattr(tools, "read_sheet", lambda r: reads.append(r) or json.dumps([["", "Acme", "No Roles"]]))
    monkeypatch.setattr(tools, "read_hyperlinks", lambda r: reads.append(r) or "[]")
    monkeypatch.setattr(tools, "set_error", lambda cell, message: marked.append(cell))
    assert tools.mark_no_link_rows() == [2]
    assert reads == ["Roles!A2:D", "Roles!C2:C"]
    assert marked == ["Roles!C2"]


def test_format_error_column_targets_the_roles_tab(sheets, monkeypatch):
    asked = []
    monkeypatch.setattr(tools, "_sheet_id", lambda s: asked.append(s) or 0)
    tools.format_error_column()
    assert asked == ["Roles"]


def _token_with_sheets_only(monkeypatch, tmp_path):
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"scopes": tools.SHEETS_SCOPES}))
    monkeypatch.setattr(tools, "TOKEN_FILE", str(token))


def test_scheduled_run_with_an_old_token_fails_at_once_instead_of_opening_a_browser(monkeypatch, tmp_path):
    _token_with_sheets_only(monkeypatch, tmp_path)
    monkeypatch.setenv("NO_BROWSER_AUTH", "1")
    monkeypatch.setattr(tools.InstalledAppFlow, "from_client_secrets_file", lambda *a: pytest.fail("opened a browser"))
    with pytest.raises(RuntimeError, match="sign-in"):
        tools.get_google_credentials()


def test_browser_sign_in_stops_waiting_after_a_while(monkeypatch, tmp_path):
    _token_with_sheets_only(monkeypatch, tmp_path)
    monkeypatch.delenv("NO_BROWSER_AUTH", raising=False)
    seen = {}

    class Flow:
        def run_local_server(self, **kw):
            seen.update(kw)
            return SimpleNamespace(to_json=lambda: "{}")

    monkeypatch.setattr(tools.InstalledAppFlow, "from_client_secrets_file", lambda *a: Flow())
    tools.get_google_credentials()
    assert seen.get("timeout_seconds")


# --- timeouts are retried once -----------------------------------------------

from curl_cffi.requests import exceptions as cffi_exceptions


def test_a_timeout_is_retried_once_and_the_second_answer_is_used():
    responses = [cffi_exceptions.Timeout("curl: (28) timed out"), FakeResponse("<title>Data Analyst</title>")]

    def get(*args, **kwargs):
        answer = responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with patch("tools.cffi_requests.get", side_effect=get) as mock_get:
        result = json.loads(tools.check_url("https://x.test/job", "Data Analyst"))
    assert mock_get.call_count == 2
    assert result["title_match"] is True


def test_a_second_timeout_is_raised_so_the_caller_can_record_it():
    with patch("tools.cffi_requests.get", side_effect=cffi_exceptions.Timeout("curl: (28) timed out")) as mock_get:
        with pytest.raises(cffi_exceptions.Timeout):
            tools.check_url("https://x.test/job", "Data Analyst")
    assert mock_get.call_count == 2  # tried twice, not more


def test_an_error_that_is_not_a_timeout_is_not_retried():
    with patch("tools.cffi_requests.get", side_effect=cffi_exceptions.ConnectionError("refused")) as mock_get:
        with pytest.raises(cffi_exceptions.ConnectionError):
            tools.check_url("https://x.test/job", "Data Analyst")
    assert mock_get.call_count == 1


# --- a page titled "Not found" is a dead posting -------------------------------

@pytest.mark.parametrize("title", ["Not found - Umbrella", "not found", "  Page Not Found | Acme"])
def test_a_not_found_title_marks_the_posting_dead(title):
    assert check(f"<title>{title}</title>", "Forward Deployed Engineer")["dead_posting"] is True


@pytest.mark.parametrize("title", ["Forward Deployed Engineer", "Customer Not Found Engineer", "Notable Hire"])
def test_other_titles_are_not_dead(title):
    assert check(f"<title>{title}</title>", "Forward Deployed Engineer")["dead_posting"] is False


def test_a_404_page_is_not_called_dead_by_title():
    assert check("<title>Not found</title>", "Anything", status_code=404)["dead_posting"] is False
