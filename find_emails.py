"""Find an email for every unaccepted LinkedIn connection request with none on the sheet.

Glue between connections.py (who to chase) and email_finder.py (Parallel lookup).
"""
import json

import connections
import email_finder
import tools
from contacts import COMPANY, EMAIL, PERSON, _norm, upsert_contacts


def missing_email(contacts: list, sheet_rows: list) -> list:
    """The `contacts` with no email on the Contacts tab. `sheet_rows` are its rows without the header."""
    have_email = {
        (_norm(r[PERSON]), _norm(r[COMPANY]))
        for r in sheet_rows
        if len(r) > EMAIL and r[EMAIL].strip()
    }
    return [c for c in contacts if (_norm(c["person"]), _norm(c["company"])) not in have_email]


def find_emails_for_unaccepted(contacts: list | None = None, finder=email_finder.find_email) -> list:
    """One dict per contact: the contact's fields plus the email result, or {"error": ...}.

    `contacts` defaults to the unaccepted requests with no email on the Contacts
    tab, so each lookup is one Parallel would charge for. A failed lookup is
    recorded on its own row and does not stop the rest.
    """
    if contacts is None:
        contacts = missing_email(connections.list_unaccepted(), json.loads(tools.read_sheet("Contacts!A2:F")))
    results = []
    for contact in contacts:
        try:
            results.append({**contact, **finder(contact["person"], contact["company"])})
        except Exception as e:
            results.append({**contact, "error": str(e)})
    return results


def contact_entries(results: list) -> list:
    """A contact entry for each result that found an email. Errors and "not_found" are dropped."""
    return [
        {"person": r["person"], "company": r["company"], "email": r["email"].strip()}
        for r in results
        if not r.get("error") and (r.get("email") or "").strip() and r.get("email_type") != "not_found"
    ]


def write_emails_to_contacts(results: list) -> list:
    """Write found emails to the Contacts tab. Returns upsert_contacts' per-entry results."""
    return upsert_contacts(contact_entries(results))


if __name__ == "__main__":
    results = find_emails_for_unaccepted()
    print(json.dumps(results, indent=2))
    print(json.dumps(write_emails_to_contacts(results), indent=2))
