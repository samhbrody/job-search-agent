"""Check one job posting and record the outcome on the Roles tab.

Called by tests/test_live.py for each row with a link. The Error cell (column D)
is written before the Date cell (column A), so a row stamped with today's date
always has today's result next to it. If any write fails, the failure is put
in the Error cell too and returned, so a stale "Passed checks" never stands in
for a run that went wrong.
"""
import json

import tools

CLOSED = "Closed"


def _current_error(cell: str) -> str:
    sheet = cell.split("!")[0]
    rows = json.loads(tools.read_sheet(f"{sheet}!D{tools.row_of(cell)}"))
    return rows[0][0] if rows and rows[0] else ""


def _record_write_failure(cell: str, failure: str, reason: str) -> None:
    """Best effort: put the failure on the row. If the sheet is unreachable this fails too, which is fine."""
    for write in (lambda: tools.set_error(cell, f"{failure} (check result: {reason})"), lambda: tools.set_date_checked(cell)):
        try:
            write()
        except Exception:
            pass


def check_listing(link: dict) -> str:
    """Check `link` ({cell, text, url, company}), write the result to the sheet, return why it failed.

    Returns "" when the posting is live and its title matches.
    """
    cell, role = link["cell"], link["text"]
    label = f"{link['company']} / {role}" if link.get("company") else role
    result, error = None, ""
    try:
        result = json.loads(tools.check_url(link["url"], role))
        error = tools.error_for(result)  # non-200, no title, or any unknown state
    except Exception as e:  # e.g. a timeout that survived its retry: record why
        error = f"Check errored: {type(e).__name__}: {e}"

    not_found = bool(result) and not result.get("ok") and result.get("status") == 404
    dead = bool(result) and bool(result.get("dead_posting"))
    overwrote = bool(result) and result["title_match"] is False and not dead
    if dead:
        reason = f'Dead posting: page titled "{result["found_title"]}"'
    elif overwrote:  # the old title goes in column D, so the change can be undone
        reason = f'{tools.OVERWRITE_PREFIX} was "{role}", now "{result["found_title"]}"'
    else:
        reason = error or tools.PASSED_MESSAGE
    failure = "" if reason == tools.PASSED_MESSAGE else reason

    try:
        note = reason
        if dead or not_found:
            tools.set_status([tools.row_of(cell)], CLOSED)
            note = f"{reason}. Status set to {CLOSED}."
        if dead:
            earlier = _current_error(cell)
            if earlier.startswith(tools.OVERWRITE_PREFIX):  # don't lose the original title
                note += f" {earlier}"
        tools.set_error(cell, note)
        if overwrote:
            tools.set_title(cell, result["found_title"])
        tools.set_date_checked(cell)
    except Exception as e:
        failure = f"Sheet write failed: {type(e).__name__}: {e}"
        _record_write_failure(cell, failure, reason)
    return f"{label}: {failure}" if failure else ""
