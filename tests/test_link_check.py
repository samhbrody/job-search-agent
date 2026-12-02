import json

import pytest

import link_check
import tools

LINK = {"cell": "Roles!C9", "text": "Forward Deployed Engineer", "url": "https://x.test/job", "company": "Acme"}


def result(**kw):
    base = {"ok": True, "status": 200, "title_match": True, "found_title": "Forward Deployed Engineer", "dead_posting": False}
    return json.dumps({**base, **kw})


@pytest.fixture
def sheet(monkeypatch):
    """Replaces every sheet write with a recorder; `calls` is the ordered list of (name, args)."""
    calls = []
    state = {"check": lambda url, title: result(), "error_cell": "", "fail": {}}

    def record(name):
        def fake(*args):
            calls.append((name, args))
            if name in state["fail"] and state["fail"][name] > 0:
                state["fail"][name] -= 1
                raise TimeoutError("The read operation timed out")
        return fake

    monkeypatch.setattr(tools, "check_url", lambda url, title: state["check"](url, title))
    monkeypatch.setattr(tools, "read_sheet", lambda rng: json.dumps([[state["error_cell"]]] if state["error_cell"] else []))
    for name in ("set_error", "set_title", "set_status", "set_date_checked"):
        monkeypatch.setattr(tools, name, record(name))
    state["calls"] = calls
    return state


def names(sheet):
    return [name for name, _ in sheet["calls"]]


def error_written(sheet):
    return [args[1] for name, args in sheet["calls"] if name == "set_error"]


def test_a_passing_listing_records_passed_checks_and_the_date(sheet):
    assert link_check.check_listing(LINK) == ""
    assert error_written(sheet) == ["Passed checks"]
    assert names(sheet) == ["set_error", "set_date_checked"]


def test_the_error_is_written_before_the_date_so_a_stamped_row_always_has_its_result(sheet):
    link_check.check_listing(LINK)
    assert names(sheet).index("set_error") < names(sheet).index("set_date_checked")


def test_a_404_is_recorded_and_returned_with_the_company_and_role(sheet):
    sheet["check"] = lambda url, title: result(ok=False, status=404, title_match=None, found_title=None)
    failure = link_check.check_listing(LINK)
    assert error_written(sheet) == ["Check failed: HTTP 404. Status set to Closed."]
    assert failure == "Acme / Forward Deployed Engineer: Check failed: HTTP 404"
    assert ("set_status", ([9], "Closed")) in sheet["calls"]


def test_other_http_errors_do_not_close_the_row(sheet):
    sheet["check"] = lambda url, title: result(ok=False, status=500, title_match=None, found_title=None)
    link_check.check_listing(LINK)
    assert "set_status" not in names(sheet)


def test_a_changed_title_overwrites_the_role_and_keeps_the_old_one_in_the_error(sheet):
    sheet["check"] = lambda url, title: result(title_match=False, found_title="Solutions Architect")
    failure = link_check.check_listing(LINK)
    assert ("set_title", ("Roles!C9", "Solutions Architect")) in sheet["calls"]
    assert error_written(sheet) == ['Overwrote Role: was "Forward Deployed Engineer", now "Solutions Architect"']
    assert "Overwrote Role" in failure


def test_a_timeout_that_survived_the_retry_is_recorded_not_lost(sheet):
    def timeout(url, title):
        raise TimeoutError("curl: (28) Operation timed out")

    sheet["check"] = timeout
    failure = link_check.check_listing(LINK)
    assert error_written(sheet) == ["Check errored: TimeoutError: curl: (28) Operation timed out"]
    assert "Check errored: TimeoutError" in failure
    assert "set_date_checked" in names(sheet)


def test_a_dead_posting_closes_the_row_and_leaves_the_role_alone(sheet):
    sheet["check"] = lambda url, title: result(title_match=False, found_title="Not found - Acme", dead_posting=True)
    failure = link_check.check_listing(LINK)
    assert ("set_status", ([9], "Closed")) in sheet["calls"]
    assert "set_title" not in names(sheet)
    assert error_written(sheet) == ['Dead posting: page titled "Not found - Acme". Status set to Closed.']
    assert "Dead posting" in failure


def test_a_dead_posting_keeps_an_earlier_overwrite_record_in_the_error_cell(sheet):
    earlier = 'Overwrote Role: was "Forward Deployed Engineer, Legal", now "Not found - Acme"'
    sheet["error_cell"] = earlier
    sheet["check"] = lambda url, title: result(found_title="Not found - Acme", dead_posting=True)
    link_check.check_listing(LINK)
    assert error_written(sheet) == [f'Dead posting: page titled "Not found - Acme". Status set to Closed. {earlier}']


def test_a_failed_sheet_write_is_recorded_in_the_error_column(sheet):
    sheet["fail"] = {"set_error": 1}  # the first write fails, the next one works
    failure = link_check.check_listing(LINK)
    assert failure == "Acme / Forward Deployed Engineer: Sheet write failed: TimeoutError: The read operation timed out"
    assert error_written(sheet)[-1] == "Sheet write failed: TimeoutError: The read operation timed out (check result: Passed checks)"
    assert "set_date_checked" in names(sheet)  # the row shows it was checked today, with the failure on it


def test_a_status_write_that_fails_after_a_dead_posting_is_reported_too(sheet):
    sheet["check"] = lambda url, title: result(found_title="Not found - Acme", dead_posting=True)
    sheet["fail"] = {"set_status": 1}
    failure = link_check.check_listing(LINK)
    assert "Sheet write failed: TimeoutError" in failure
    assert "Sheet write failed" in error_written(sheet)[-1]


def test_when_even_the_failure_cannot_be_written_it_is_still_returned_not_raised(sheet):
    sheet["fail"] = {"set_error": 5}
    failure = link_check.check_listing(LINK)
    assert "Sheet write failed: TimeoutError" in failure
