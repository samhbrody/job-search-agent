"""Sync one contact's email threads into the Roles, Touches and Contacts tabs.

    python sync_email.py dana.reyes@examplehire.test            # dry run: print the plan
    python sync_email.py dana.reyes@examplehire.test --apply    # write it to the sheet
    python sync_email.py a@b.com --company "Acme"         # when the domain isn't the company name
    python sync_email.py a@b.com c@d.com                  # several contacts
    python sync_email.py --all [--apply]                  # every contact on the Contacts tab with an email

For a scheduled run (daily_run.py runs this):
    python sync_email.py --all --apply --only-new --no-deletes
--only-new skips contacts whose emails are all on the sheet already (no Claude call).
--no-deletes holds back any Touches row deletion and lists it in the log for a manual run.
The exit code is 1 if any contact failed.

Reading is Gmail read-only. Nothing is written without --apply.
"""
import argparse
import json
import os
from datetime import date, datetime

import contacts
import email_decisions
import gmail_client
import tools
import touches

ROLES = tools.ROLES_SHEET
NO_EXCHANGE = "no email exchange in Gmail"


def thread_messages(address: str, service=None) -> list:
    """Every message with this address across all its threads, oldest first, no repeats."""
    seen, messages = set(), []
    for thread in gmail_client.search_threads(address, service=service):
        for m in gmail_client.get_thread(thread["id"], service=service):
            if m["id"] not in seen:
                seen.add(m["id"])
                messages.append(m)
    return sorted(messages, key=lambda m: m["date"] or "")


def plan_sync(address: str, company: str = "", messages: list | None = None, client=None, today: date | None = None,
              only_new: bool = False, allow_deletes: bool = True) -> dict | None:
    """Work out every sheet change for this contact without writing anything.

    only_new: return None, before any Claude call, when every email is already on the Touches tab.
    allow_deletes: when False, Touches deletions go in plan["held_back"] instead of being planned.

    An address on the Contacts tab with no mail in Gmail returns {"skipped": reason}.
    One that isn't on the tab raises ValueError: with no mail either, it is probably a typo.
    """
    messages = messages if messages is not None else thread_messages(address)
    contact_rows = json.loads(tools.read_sheet(f"{contacts.SHEET}!A{contacts.FIRST_ROW}:H"))
    if not messages:
        if contacts.row_with_email(contact_rows, address) is None:
            raise ValueError(f"No email found with {address}")
        return {"skipped": NO_EXCHANGE}
    roles_rows = json.loads(tools.read_sheet(f"{ROLES}!A2:E"))
    entry = contacts.entry_from_gmail(address, messages, company, known_name=contacts.name_on_sheet(contact_rows, address))
    if not company:  # the domain is only a guess: prefer the company of a row with the same name
        same_name = [r for r in contact_rows if len(r) > 2 and touches._norm(r[contacts.PERSON]) == touches._norm(entry["person"])]
        if len(same_name) == 1 and same_name[0][contacts.COMPANY].strip():
            entry["company"], entry["guessed"] = same_name[0][contacts.COMPANY].strip(), []
    roles = email_decisions.candidate_roles(roles_rows)
    existing_touches = json.loads(tools.read_sheet(f"{touches.SHEET}!A{touches.FIRST_ROW}:I"))
    # The ID doesn't depend on the decision, and Claude needs this contact's Touches rows to judge them.
    contact_id = contacts.plan_contact_upserts(contact_rows, [entry])["results"][0]["contact_id"]
    if only_new and not touches.plan_touch_writes(
        existing_touches, touches.entries_from_gmail(contact_id, messages)
    )["ops"]:
        return None
    decision = email_decisions.decide(
        messages, entry, roles, today, client, touch_rows=touches.contact_rows(existing_touches, contact_id)
    )
    entry["counterpart_type"], entry["title"] = decision["counterpart_type"], decision["title"]

    contact_plan = contacts.plan_contact_upserts(contact_rows, [entry])
    held_back = [f for f in decision["touch_fixes"] if not allow_deletes and f["action"] == "delete"]
    fixes = [f for f in decision["touch_fixes"] if f not in held_back]
    fix_plan = touches.plan_touch_fixes(existing_touches, contact_id, fixes)
    touch_entries = touches.entries_from_gmail(contact_id, messages)
    touch_plan = touches.plan_touch_writes(fix_plan["rows_after"], touch_entries)  # rows as they will be after the fixes
    return {
        "contact_id": contact_id,
        "contact": contact_plan,
        "touch_fixes": fix_plan,
        "held_back": held_back,
        "touches": touch_plan,
        "role_updates": decision["role_updates"],
        "new_roles": decision["new_roles"],
        "_today": (today or date.today()).isoformat(),
    }


def apply_roles(plan: dict) -> None:
    """Write status changes (grouped, one request per status) and append new roles."""
    by_status = {}
    for u in plan["role_updates"]:
        by_status.setdefault(u["status"], []).append(u["row"])
    for status, rows in by_status.items():
        tools.set_status(rows, status, sheet=ROLES)
    if plan["new_roles"]:
        tools._sheets_service().spreadsheets().values().append(
            spreadsheetId=os.environ["SPREADSHEET_ID"],
            range=f"{ROLES}!A1",
            valueInputOption="USER_ENTERED",
            body={"values": [
                [plan["_today"], _lit(n["company"]), _lit(n["role"]), "", n["status"]]
                for n in plan["new_roles"]
            ]},
        ).execute()


def _lit(text: str) -> str:
    return touches._literal(text.strip())


def apply_plan(plan: dict) -> None:
    contacts.apply_plan(plan["contact"])  # first: Touches formulas look the contact up by ID
    touches.apply_fixes(plan["touch_fixes"])  # before the adds: their row numbers assume the fixes are done
    touches.apply_ops(plan["touches"]["ops"])
    apply_roles(plan)


def describe(plan: dict) -> str:
    c = plan["contact"]
    lines = [f"Contact {plan['contact_id']}: {c['results'][0]['action']}"]
    for conflict in c["results"][0]["conflicts"]:
        lines.append(f"  conflict, kept sheet value: {conflict}")
    if c["results"][0]["guessed"]:
        lines.append(f"  guessed from email address: {c['results'][0]['guessed']}")
    for row in c["new_rows"]:
        lines.append(f"  new row {row['row']}: {row['cells'][1:6]}")
    for row, cells in c["updates"].items():
        lines.append(f"  row {row}: fill {cells}")
    lines.append(f"Touches: {len(plan['touches']['ops'])} to add, {len(plan['touches']['skipped'])} already on the sheet")
    fixes = plan["touch_fixes"]
    for u in fixes["updates"]:
        lines.append(f"Touches row {u['row']}: set {u['cells']}")
    for row in fixes["deletes"]:
        lines.append(f"Touches row {row}: DELETE")
    for f in plan["held_back"]:
        lines.append(f"Touches row {f['row']}: DELETE held back, run by hand to apply ({f.get('reason', '')})")
    for f in fixes["rejected"]:
        lines.append(f"Touches fix rejected (not this contact's row or invalid): {f}")
    for u in plan["role_updates"]:
        lines.append(f"Roles row {u['row']} {u['company']} / {u['role']}: {u['was']} -> {u['status']} ({u['reason']})")
    for n in plan["new_roles"]:
        lines.append(f"Roles new: {n['company']} / {n['role']} as {n['status']} ({n['reason']})")
    return "\n".join(lines)


def contact_addresses() -> list:
    """Distinct email addresses on the Contacts tab, in sheet order. Blank cells and "N/A" are skipped."""
    rows = json.loads(tools.read_sheet(f"{contacts.SHEET}!A{contacts.FIRST_ROW}:H"))
    found = []
    for r in rows:
        address = r[contacts.EMAIL].strip() if len(r) > contacts.EMAIL else ""
        if "@" in address and address.lower() not in [a.lower() for a in found]:
            found.append(address)
    return found


def sync_many(addresses: list, company: str = "", apply: bool = False, plan_fn=None, apply_fn=None, **plan_options) -> list:
    """Run one contact after another. Returns [{address, plan | skipped | error}].

    plan_options go to plan_sync (only_new, allow_deletes). A contact with
    nothing to sync comes back as {address, skipped}.

    One contact failing (no email found, API error) is recorded and the rest
    still run. When applying, each contact is written before the next is
    planned, because inserted Touches rows and new IDs change what the next
    plan must see.
    """
    plan_fn, apply_fn = plan_fn or plan_sync, apply_fn or apply_plan
    results = []
    for address in addresses:
        try:
            plan = plan_fn(address, company, **plan_options) or {"skipped": "no new email"}
            if "skipped" in plan:
                results.append({"address": address, "skipped": plan["skipped"]})
                continue
            if apply:
                apply_fn(plan)
            results.append({"address": address, "plan": plan})
        except Exception as e:  # keep going: report it with this address
            results.append({"address": address, "error": f"{type(e).__name__}: {e}"})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("addresses", nargs="*")
    parser.add_argument("--all", action="store_true", help="every contact on the Contacts tab that has an email")
    parser.add_argument("--company", default="", help="company for the given addresses (not used with --all)")
    parser.add_argument("--apply", action="store_true", help="write to the sheet (default is a dry run)")
    parser.add_argument("--only-new", action="store_true", help="skip contacts with no email missing from the sheet")
    parser.add_argument("--no-deletes", action="store_true", help="hold back Touches row deletions")
    args = parser.parse_args(argv)
    if args.all == bool(args.addresses):
        parser.error("give one or more addresses, or --all")
    if args.all and args.company:
        parser.error("--company can't be used with --all")
    print(f"sync_email {datetime.now().isoformat(timespec='seconds')} {'APPLY' if args.apply else 'dry run'}")
    try:
        addresses = contact_addresses() if args.all else args.addresses
    except Exception as e:  # e.g. expired Google sign-in on an unattended run
        print(f"FAILED to start: {type(e).__name__}: {e}")
        return 1
    results = sync_many(addresses, args.company, args.apply, only_new=args.only_new, allow_deletes=not args.no_deletes)
    for result in results:
        if "plan" in result:
            print(f"== {result['address']}\n{describe(result['plan'])}")
        elif "skipped" in result:
            print(f"== {result['address']}: skipped ({result['skipped']})")
        else:
            print(f"== {result['address']}\n  FAILED: {result['error']}")
    failed = sum("error" in r for r in results)
    print(("Written." if args.apply else "Dry run: nothing written. Re-run with --apply.") + f" {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
