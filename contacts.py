"""Create or update rows on the Contacts tab (an upsert) and return each contact's ID.

Contacts columns: Contact ID, Person, Company, Title, Counterpart Type, Email,
Messages sent, Last touch. The last two are formulas over the Touches tab, so a
new row gets those formulas, not typed numbers.

An entry matches an existing row by email, or failing that by person + company.
A match only has its blank cells filled in; a cell that already holds a
different value is left alone and reported as a conflict. No match creates a
row with the next free ID (C011, C012, ...).
"""
import json
import os
import re
from email.utils import getaddresses

import tools
from touches import _literal, _norm

SHEET = "Contacts"
FIRST_ROW = 2
ID, PERSON, COMPANY, TITLE, TYPE, EMAIL = range(6)
LETTERS = "ABCDEF"
COUNTERPART_TYPES = ("Agency Recruiter", "In-House Recruiter", "Hiring Manager", "Founder/CEO", "Other")
FIELDS = {"person": PERSON, "company": COMPANY, "title": TITLE, "counterpart_type": TYPE, "email": EMAIL}
FREE_MAIL = {"gmail", "yahoo", "outlook", "hotmail", "icloud", "aol", "proton", "protonmail", "live", "msn"}


def clean_entry(entry: dict) -> dict:
    """Validate one entry. Needs a person and at least an email or a company."""
    e = {k: str(entry.get(k) or "").strip() for k in FIELDS}
    if not e["person"]:
        raise ValueError("Contact entry needs a person")
    if not e["email"] and not e["company"]:
        raise ValueError(f"Contact {e['person']!r} needs an email or a company to be matched")
    if e["counterpart_type"] and e["counterpart_type"] not in COUNTERPART_TYPES:
        raise ValueError(f"Counterpart Type must be one of {COUNTERPART_TYPES}, got {e['counterpart_type']!r}")
    e["guessed"] = list(entry.get("guessed") or [])
    return e


def build_row(sheet_row: int, contact_id: str, e: dict) -> list:
    n = sheet_row
    return [
        contact_id, _literal(e["person"]), _literal(e["company"]), _literal(e["title"]),
        e["counterpart_type"], _literal(e["email"]),
        f'=COUNTIFS(Touches!$B$2:$B,A{n},Touches!$F$2:$F,"Message Sent")',
        f"=MAXIFS(Touches!$A$2:$A,Touches!$B$2:$B,A{n})",
    ]


def _find(rows: list, e: dict):
    """Index of the row this entry refers to, or None."""
    if e["email"]:
        for i, r in enumerate(rows):
            if r[EMAIL].strip().lower() == e["email"].lower():
                return i
    for i, r in enumerate(rows):
        if _norm(r[PERSON]) == _norm(e["person"]) and _norm(r[COMPANY]) == _norm(e["company"]):
            return i
    return None


def plan_contact_upserts(existing: list, entries: list, first_row: int = FIRST_ROW) -> dict:
    """Decide what to write. `existing` are Contacts rows without the header.

    Returns {"results": [...], "updates": {sheet row: {column letter: value}},
    "new_rows": [{"row", "cells"}]}. results[i] answers entries[i] with
    contact_id, action ("created" | "updated" | "unchanged"), conflicts, guessed.
    """
    rows = [(list(r) + [""] * 6)[:8] for r in existing]
    ids = [int(m.group(1)) for r in rows if (m := re.fullmatch(r"C(\d+)", r[ID].strip()))]
    next_id = max(ids, default=0) + 1
    results, updates, new_rows = [], {}, []
    for raw in entries:
        e = clean_entry(raw)
        i = _find(rows, e)
        if i is None:
            cid = f"C{next_id:03d}"
            next_id += 1
            sheet_row = first_row + len(rows)
            cells = build_row(sheet_row, cid, e)
            new_rows.append({"row": sheet_row, "cells": cells})
            rows.append(cells)
            results.append({"contact_id": cid, "action": "created", "conflicts": [], "guessed": e["guessed"]})
            continue
        row, sheet_row = rows[i], first_row + i
        changed, conflicts = {}, []
        for field in ("title", "counterpart_type", "email", "company"):
            col, value = FIELDS[field], e[field]
            if not value:
                continue
            if not row[col].strip():
                row[col] = value
                changed[LETTERS[col]] = _literal(value)
            elif _norm(row[col]) != _norm(value):
                conflicts.append({"field": field, "sheet": row[col], "new": value})
        if changed:
            updates.setdefault(sheet_row, {}).update(changed)
        results.append({
            "contact_id": row[ID], "action": "updated" if changed else "unchanged",
            "conflicts": conflicts, "guessed": [g for g in e["guessed"] if LETTERS[FIELDS[g]] in changed],
        })
    return {"results": results, "updates": updates, "new_rows": new_rows}


def apply_plan(plan: dict, service=None) -> None:
    service = service or tools._sheets_service()
    values = service.spreadsheets().values()
    spreadsheet_id = os.environ["SPREADSHEET_ID"]
    if plan["updates"]:
        values.batchUpdate(spreadsheetId=spreadsheet_id, body={
            "valueInputOption": "USER_ENTERED",
            "data": [{"range": f"{SHEET}!{col}{row}", "values": [[v]]}
                     for row, cells in plan["updates"].items() for col, v in cells.items()],
        }).execute()
    for new in plan["new_rows"]:  # explicit row so the Messages/Last touch formulas point at it
        values.update(spreadsheetId=spreadsheet_id, range=f"{SHEET}!A{new['row']}:H{new['row']}",
                      valueInputOption="USER_ENTERED", body={"values": [new["cells"]]}).execute()


def upsert_contacts(entries: list, service=None) -> list:
    """Create or update one Contacts row per entry. Returns the per-entry results."""
    existing = json.loads(tools.read_sheet(f"{SHEET}!A{FIRST_ROW}:H"))
    plan = plan_contact_upserts(existing, entries)
    apply_plan(plan, service)
    return plan["results"]


def guess_company(address: str) -> str:
    """'dana@examplehire.test' -> 'Examplehire'. Blank for free mail providers. Always a guess."""
    domain = address.split("@")[-1].lower()
    label = domain.split(".")[0] if "." in domain else ""
    return "" if not label or label in FREE_MAIL else label.replace("-", " ").title()


def guess_name(address: str) -> str:
    """'dana.reyes@examplehire.test' -> 'Dana Reyes'. Always a guess."""
    return re.sub(r"[._+-]+", " ", address.split("@")[0]).strip().title()


def row_with_email(rows: list, address: str) -> list | None:
    """The Contacts row with this email, or None."""
    for r in rows:
        if len(r) > EMAIL and r[EMAIL].strip().lower() == address.lower():
            return r
    return None


def name_on_sheet(rows: list, address: str) -> str:
    """The Person on the Contacts row with this email, or ""."""
    row = row_with_email(rows, address)
    return row[PERSON].strip() if row else ""


def _name_in_headers(address: str, headers: list) -> str:
    """The last display name given to this address, or "". An address is not a name.

    Each header is parsed on its own: one malformed address would make getaddresses drop all of them.
    """
    names = [
        name.strip() for header in headers for name, addr in getaddresses([header])
        if addr.lower() == address.lower() and name.strip() and "@" not in name
    ]
    return names[-1] if names else ""


def entry_from_gmail(address: str, messages: list, company: str = "", title: str = "", known_name: str = "") -> dict:
    """A contact entry for `address` from gmail_client.get_thread() messages.

    The person's name is `known_name` (the sheet's, if they are on it), else the
    display name on their messages, else what the To or Cc lines call them. A name
    or company that can only come from the address is a guess, flagged in "guessed".
    """
    person = (
        known_name
        or _name_in_headers(address, [m["from"] for m in messages])
        or _name_in_headers(address, [m.get(header, "") for m in messages for header in ("to", "cc")])
    )
    guessed = []
    if not person:
        person, guessed = guess_name(address), ["person"]
    if not company:
        company = guess_company(address)
        guessed += ["company"] if company else []
    return {"person": person, "company": company, "title": title, "email": address, "guessed": guessed}
