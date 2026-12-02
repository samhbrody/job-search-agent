"""Classify a Contacts row into a Counterpart Type with plain rules (no model call).

Order: title keywords first, then website signals for recruiters. If the
evidence is missing or tied, return "" so a person can decide.
"""
import json
import os
import re
from functools import lru_cache

from curl_cffi import requests as cffi_requests

import tools

FOUNDER_TITLES = ("ceo", "founder", "co-founder", "cofounder", "chief executive")
MANAGER_TITLES = ("head of", "vp", "vice president", "director", "manager", "chief")
RECRUITER_TITLES = ("recruiter", "talent", "sourcer", "recruiting", "staffing")

# Phrases on a company's own site that point to a hire-for-clients business.
AGENCY_PHRASES = ("headhunt", "staffing", "our clients", "placement", "executive search")
# Phrases that point to an employer selling its own product.
EMPLOYER_PHRASES = ("pricing", "book a demo", "request a demo", "customers", "our platform", "our product")


def _has_word(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", text) is not None


def title_category(role: str) -> str:
    """'founder', 'manager', 'recruiter' or '' based on the job title alone."""
    role = role.lower()
    if any(_has_word(role, t) for t in FOUNDER_TITLES):
        return "founder"
    if any(_has_word(role, t) for t in RECRUITER_TITLES):
        return "recruiter"
    if any(_has_word(role, t) for t in MANAGER_TITLES):
        return "manager"
    return ""


def recruiter_kind(page_text: str) -> str:
    """'Agency Recruiter', 'In-House Recruiter', or '' if signals are absent or tied."""
    text = page_text.lower()
    agency = sum(text.count(p) for p in AGENCY_PHRASES)
    employer = sum(text.count(p) for p in EMPLOYER_PHRASES)
    if agency > employer:
        return "Agency Recruiter"
    if employer > agency:
        return "In-House Recruiter"
    return ""


def fetch_text(url: str) -> str:
    """The page's text, or "" if it can't be read, which leaves the cell blank."""
    try:
        resp = cffi_requests.get(url, impersonate="chrome", timeout=15, allow_redirects=True)
        return resp.text if resp.status_code == 200 else ""
    except Exception as e:  # keep going: DNS failure, timeout, bad URL
        print(f"Could not read {url}: {type(e).__name__}: {e}")
        return ""


def classify(role: str, website: str, fetch=fetch_text) -> str:
    """Return one of the five dropdown values, or "" when it can't be decided."""
    category = title_category(role)
    if category == "founder":
        return "Founder/CEO"
    if category == "manager":
        return "Hiring Manager"
    if category == "recruiter" and website:
        return recruiter_kind(fetch(website))
    return ""


def company_websites() -> dict:
    """Lower-cased company name -> website, from the hyperlink on Roles column B."""
    resp = tools._sheets_service().spreadsheets().get(
        spreadsheetId=os.environ["SPREADSHEET_ID"],
        ranges=["Roles!B2:B"],
        fields="sheets(data(rowData(values(formattedValue,hyperlink))))",
    ).execute()
    sites = {}
    for row in resp["sheets"][0]["data"][0].get("rowData", []):
        cell = (row.get("values") or [{}])[0]
        if cell.get("hyperlink") and cell.get("formattedValue"):
            sites.setdefault(cell["formattedValue"].strip().lower(), cell["hyperlink"])
    return sites


def fill_counterpart_types() -> dict:
    """Fill blank Counterpart Type cells (Contacts column E). Returns {row number: value}.

    Contacts columns: Contact ID, Person, Company, Title, Counterpart Type.
    Never overwrites a value already in the cell, and leaves a cell blank when
    classify() can't decide.
    """
    rows = json.loads(tools.read_sheet("Contacts!A2:E"))
    sites = company_websites()
    cached_fetch = lru_cache(maxsize=None)(fetch_text)  # one page fetch per company
    updates = {}
    for number, row in enumerate(rows, start=2):
        row = row + [""] * (5 - len(row))
        company, role, current = row[2], row[3], row[4]
        if current.strip():
            continue
        value = classify(role, sites.get(company.strip().lower(), ""), cached_fetch)
        if value:
            updates[number] = value
    if updates:
        tools._sheets_service().spreadsheets().values().batchUpdate(
            spreadsheetId=os.environ["SPREADSHEET_ID"],
            body={
                "valueInputOption": "RAW",
                "data": [{"range": f"'Contacts'!E{n}", "values": [[v]]} for n, v in updates.items()],
            },
        ).execute()
    return updates


if __name__ == "__main__":
    print(fill_counterpart_types())
