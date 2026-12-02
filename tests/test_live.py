"""Live checks against the real job postings in the Google Sheet.

Skipped by default. Run with:  RUN_LIVE=1 python -m pytest tests/test_live.py
Uses your Google login and plain web requests only (no Anthropic API calls).
Rows are only checked if Status (column E) is blank, "Not contacted" or "Contacted".
Blank Status cells are set to "Not contacted".
WRITES to the sheet (see link_check.py): each row's Error column (D) gets the result and
its Date column (A) is set to the day it was checked. A timeout is retried once.
- A row that passes every check gets "Passed checks".
- On a title mismatch the Role cell (C) is replaced with the title found, and column D
  records the old and new title.
- A page titled "Not found" is a dead posting: the row's Status becomes "Closed", the Role
  is left alone, and column D says so.
- A non-200, a missing title, an exception or a failed sheet write is written to column D.
"No Roles" rows with no link get "No link to check".
"""
import json
import os

import pytest

import link_check
import tools

LIVE = os.environ.get("RUN_LIVE") == "1"


def _links():
    # Only touch the network when live tests were asked for; otherwise the
    # empty list makes pytest skip the test.
    if not LIVE:
        return []
    links = json.loads(tools.read_hyperlinks(f"{tools.ROLES_SHEET}!C2:C"))
    statuses = tools.read_statuses()
    companies = json.loads(tools.read_sheet(f"{tools.ROLES_SHEET}!B2:B"))
    for link in links:
        row = tools.row_of(link["cell"])
        link["status"] = statuses.get(row, "")
        link["company"] = companies[row - 2][0] if row - 2 < len(companies) and companies[row - 2] else ""
    return links


@pytest.mark.parametrize("link", _links(), ids=lambda link: link["cell"])
def test_listing_is_live_and_title_matches(link):
    if not tools.should_check(link["status"]):  # only blank / not contacted / contacted
        pytest.skip(f"status is {link['status']!r}")
    failure = link_check.check_listing(link)  # writes the result to the sheet
    assert not failure, failure


@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE=1 to touch the real sheet")
def test_no_roles_rows_without_links_are_marked():
    rows = tools.mark_no_link_rows()
    col_d = json.loads(tools.read_sheet(f"{tools.ROLES_SHEET}!D2:D"))
    for number in rows:
        assert col_d[number - 2] == [tools.NO_LINK_MESSAGE], f"row {number}"


@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE=1 to touch the real sheet")
def test_blank_statuses_become_not_contacted():
    filled = tools.fill_blank_statuses()
    statuses = tools.read_statuses()
    for number in filled:
        assert statuses[number] == tools.DEFAULT_STATUS, f"row {number}"
