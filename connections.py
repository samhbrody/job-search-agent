"""List LinkedIn connection requests you sent that were never accepted.

The Touches tab has no "accepted" flag, so we infer it: LinkedIn only allows a
DM between connected people, so a `LinkedIn DM` row for the same person on or
after the request date means it was accepted. InMail does not count, because it
works without a connection. A request is "unaccepted" once WAIT_DAYS have passed
with no such DM.

A contact whose Status on the Contacts tab is "Closed" is skipped.
"""
import json
from datetime import date, datetime

import tools

WAIT_DAYS = 3

# Touches columns (0-based): Date, Contact ID, Person, Company, Channel, Entry type.
# Person and Company are looked up from the Contacts tab by formula.
CONTACT_ID, DATE, PERSON, COMPANY, CHANNEL, ENTRY_TYPE = 1, 0, 2, 3, 4, 5


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _parse(text: str):
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def unaccepted(rows: list, today: date | None = None, wait_days: int = WAIT_DAYS, first_row: int = 2, closed: frozenset = frozenset()) -> list:
    """Sent connection requests with no later DM, older than `wait_days`.

    `rows` are Touches rows without the header; `first_row` is the sheet row
    number of rows[0]. Returns [{"row", "date", "company", "person"}].
    """
    today = today or date.today()
    dm_dates = {}  # (company, person) -> dates of LinkedIn DM rows
    requests = []
    for number, row in enumerate(rows, start=first_row):
        row = row + [""] * (ENTRY_TYPE + 1 - len(row))
        when = _parse(row[DATE])
        person = (_norm(row[COMPANY]), _norm(row[PERSON]))
        if when is None or not all(person):
            continue
        channel = _norm(row[CHANNEL])
        if channel == "linkedin dm":
            dm_dates.setdefault(person, []).append(when)
        elif channel == "linkedin connection" and _norm(row[ENTRY_TYPE]) == "message sent":
            requests.append((number, when, person, row))

    result = []
    for number, when, person, row in requests:
        if _norm(row[CONTACT_ID]) in closed:
            continue
        if (today - when).days < wait_days:
            continue
        if any(d >= when for d in dm_dates.get(person, [])):
            continue
        result.append({"row": number, "date": row[DATE].strip(), "company": row[COMPANY].strip(), "person": row[PERSON].strip()})
    return result


def closed_contacts(rows: list) -> frozenset:
    """Contact IDs (lowercased) whose Status is Closed. `rows` include the header.

    No Status column on the Contacts tab means nobody is closed.
    """
    if not rows:
        return frozenset()
    headers = [_norm(h) for h in rows[0]]
    if "status" not in headers or "contact id" not in headers:
        return frozenset()
    status, ident = headers.index("status"), headers.index("contact id")
    return frozenset(
        _norm(r[ident]) for r in rows[1:] if len(r) > max(status, ident) and _norm(r[status]) == "closed" and _norm(r[ident])
    )


def list_unaccepted() -> list:
    """Read the Touches tab and return its unaccepted connection requests."""
    closed = closed_contacts(json.loads(tools.read_sheet("Contacts!A1:Z")))
    return unaccepted(json.loads(tools.read_sheet("Touches!A2:F")), closed=closed)


if __name__ == "__main__":
    print(json.dumps(list_unaccepted(), indent=2))
