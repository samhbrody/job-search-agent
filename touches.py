"""Add rows to the Touches tab: append for a new contact, insert for an existing one.

Touches columns: Date, Contact ID, Person, Company, Channel, Entry type,
Touch # (this person), Subject, Message. Person, Company and Touch # are
formulas, so we write the formulas rather than values. Touch # counts the
contact's "Message Sent" rows down to this row; because those ranges grow with
the sheet, inserting a row in the middle renumbers the rows below it by itself.

Rows for one contact stay together, oldest first. A new entry goes after that
contact's last row dated on or before it; a contact with no rows goes at the end.
plan_touch_fixes / apply_fixes correct or remove rows that are already there.
An entry already on the sheet (same contact, date, entry type and opening of the message) is skipped.
So is one whose row was corrected later: a row no entry matches can answer for
one entry with the same contact, channel and message, whatever its date or type.
"""
import json
import os
from datetime import datetime

import tools

SHEET = "Touches"
FIRST_ROW = 2
SENT, RECEIVED = "Message Sent", "Message Received"
NO_TEXT = "[No message text]"  # an email with no readable body is still a touch
DATE, CONTACT, CHANNEL, ENTRY_TYPE, SUBJECT, MESSAGE = 0, 1, 4, 5, 7, 8

_ENTRY_TYPES = {"sent": SENT, "message sent": SENT, "received": RECEIVED, "message received": RECEIVED}


def _norm(text: str) -> str:
    text = str(text).replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.lower().split())


def _same_message(a: str, b: str, length: int = 80) -> bool:
    """Same opening letters and digits, so hand-trimmed signatures and markup don't matter."""
    def key(text):
        return "".join(c for c in _norm(text) if c.isalnum())[:length]
    ka, kb = key(a), key(b)
    short, long_ = sorted((ka, kb), key=len)
    return ka == kb or (len(short) >= 20 and long_.startswith(short))


def _parse_date(text: str):
    try:
        return datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _literal(text: str) -> str:
    """Stop USER_ENTERED from reading text that starts with = + - @ as a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def clean_entry(entry: dict) -> dict:
    """Validate one entry and normalise its entry type. Raises ValueError if unusable."""
    missing = [k for k in ("date", "contact_id", "channel", "entry_type", "message") if not str(entry.get(k, "")).strip()]
    if missing:
        raise ValueError(f"Touch entry is missing: {', '.join(missing)}")
    entry_type = _ENTRY_TYPES.get(_norm(entry["entry_type"]))
    if entry_type is None:
        raise ValueError(f"Entry type must be sent or received, got {entry['entry_type']!r}")
    if _parse_date(entry["date"]) is None:
        raise ValueError(f"Date must be YYYY-MM-DD, got {entry['date']!r}")
    return {
        "date": entry["date"].strip(),
        "contact_id": entry["contact_id"].strip(),
        "channel": entry["channel"].strip(),
        "entry_type": entry_type,
        "subject": str(entry.get("subject", "")).strip(),
        "message": str(entry["message"]).strip(),
    }


def build_row(sheet_row: int, e: dict) -> list:
    """The nine cells for `e` at `sheet_row`, with the lookup and Touch # formulas."""
    n = sheet_row
    return [
        e["date"],
        e["contact_id"],
        f'=IFERROR(VLOOKUP($B{n},Contacts!$A$2:$C,2,FALSE),"")',
        f'=IFERROR(VLOOKUP($B{n},Contacts!$A$2:$C,3,FALSE),"")',
        e["channel"],
        e["entry_type"],
        f'=IF(F{n}="{SENT}",COUNTIFS($B${FIRST_ROW}:B{n},B{n},$F${FIRST_ROW}:F{n},"{SENT}"),"")',
        _literal(e["subject"]),
        _literal(e["message"]),
    ]


def _records(r: list, e: dict) -> bool:
    """This row records this entry exactly."""
    return (
        r[CONTACT].strip() == e["contact_id"]
        and r[DATE].strip() == e["date"]
        and _norm(r[ENTRY_TYPE]) == _norm(e["entry_type"])
        and _same_message(r[MESSAGE], e["message"])
    )


def _same_touch(r: list, e: dict) -> bool:
    """The same message on the same channel, leaving out the fields a fix can change."""
    return (
        r[CONTACT].strip() == e["contact_id"]
        and _norm(r[CHANNEL]) == _norm(e["channel"])
        and _same_message(r[MESSAGE], e["message"])
    )


def _position(rows: list, e: dict) -> int:
    """List index where `e` belongs; len(rows) means append."""
    block = [i for i, r in enumerate(rows) if r[CONTACT].strip() == e["contact_id"]]
    if not block:
        return len(rows)
    when = _parse_date(e["date"])
    on_or_before = [i for i in block if (d := _parse_date(rows[i][DATE])) is None or d <= when]
    return on_or_before[-1] + 1 if on_or_before else block[0]


def plan_touch_writes(existing: list, entries: list, first_row: int = FIRST_ROW) -> dict:
    """Decide what to write. `existing` are Touches rows without the header.

    Returns {"ops": [{"row", "insert", "cells"}], "skipped": [entry, ...]}. Apply
    the ops in order: each `row` is the sheet row at that moment, after the
    earlier ops have shifted things. `insert` False means write at the end.
    """
    rows = [(list(r) + [""] * 9)[:9] for r in existing]
    cleaned = [clean_entry(raw) for raw in entries]
    unclaimed = [r for r in rows if not any(_records(r, e) for e in cleaned)]  # may be corrected rows
    ops, skipped = [], []
    for e in cleaned:
        if any(_records(r, e) for r in rows):
            skipped.append(e)
            continue
        corrected = next((r for r in unclaimed if _same_touch(r, e)), None)
        if corrected is not None:  # each row answers for one entry, so a repeat message is still added
            unclaimed.remove(corrected)
            skipped.append(e)
            continue
        i = _position(rows, e)
        sheet_row = first_row + i
        ops.append({"row": sheet_row, "insert": i < len(rows), "cells": build_row(sheet_row, e)})
        rows.insert(i, [e["date"], e["contact_id"], "", "", e["channel"], e["entry_type"], "", e["subject"], e["message"]])
    return {"ops": ops, "skipped": skipped}


def apply_ops(ops: list, service=None) -> None:
    """Run the planned ops against the sheet, in order."""
    service = service or tools._sheets_service()
    sheets = service.spreadsheets()
    spreadsheet_id = os.environ["SPREADSHEET_ID"]
    for op in ops:
        row = op["row"]
        if op["insert"]:
            sheets.batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": [{"insertDimension": {
                    "range": {"sheetId": tools._sheet_id(SHEET), "dimension": "ROWS",
                              "startIndex": row - 1, "endIndex": row},
                    "inheritFromBefore": row > FIRST_ROW,
                }}]},
            ).execute()
        sheets.values().update(
            spreadsheetId=spreadsheet_id,
            range=f"{SHEET}!A{row}:I{row}",
            valueInputOption="USER_ENTERED",
            body={"values": [op["cells"]]},
        ).execute()


def add_touches(entries: list, service=None) -> dict:
    """Append or insert one Touches row per entry. Returns {"added": [rows], "skipped": [entries]}."""
    existing = json.loads(tools.read_sheet(f"{SHEET}!A{FIRST_ROW}:I"))
    plan = plan_touch_writes(existing, entries)
    apply_ops(plan["ops"], service)
    return {"added": [op["row"] for op in plan["ops"]], "skipped": plan["skipped"]}


ENTRY_TYPES = (SENT, RECEIVED, "Interview")
COLUMN_OF = {"date": "A", "channel": "E", "entry_type": "F"}
_FIELD_INDEX = {"date": DATE, "channel": CHANNEL, "entry_type": ENTRY_TYPE}


def contact_rows(existing: list, contact_id: str, first_row: int = FIRST_ROW) -> list:
    """This contact's Touches rows as dicts, with their sheet row numbers."""
    out = []
    for n, r in enumerate(existing, first_row):
        r = (list(r) + [""] * 9)[:9]
        if r[CONTACT].strip() == contact_id:
            out.append({"row": n, "date": r[DATE], "channel": r[CHANNEL], "entry_type": r[ENTRY_TYPE],
                        "subject": r[SUBJECT], "message": r[MESSAGE]})
    return out


def plan_touch_fixes(existing: list, contact_id: str, fixes: list, first_row: int = FIRST_ROW) -> dict:
    """Plan corrections to rows already on the sheet. Never touches another contact's rows.

    A fix is {"row", "action": "delete" | "update", and for update any of
    "date", "channel", "entry_type"}. Returns {"updates": [{"row", "cells":
    {column letter: value}}], "deletes": [rows], "rows_after": the Touches rows
    as they will be once applied (use it to plan new rows), "rejected": [fix]}.
    """
    rows = [(list(r) + [""] * 9)[:9] for r in existing]
    updates, deletes, rejected = [], set(), []
    for fix in fixes:
        i = fix.get("row", 0) - first_row
        if not (0 <= i < len(rows)) or rows[i][CONTACT].strip() != contact_id or fix["row"] in deletes:
            rejected.append(fix)
            continue
        if fix.get("action") == "delete":
            deletes.add(fix["row"])
            continue
        changes = {k: str(fix[k]).strip() for k in COLUMN_OF if str(fix.get(k) or "").strip()}
        if fix.get("action") != "update" or not changes or (
            "date" in changes and _parse_date(changes["date"]) is None
        ) or ("entry_type" in changes and changes["entry_type"] not in ENTRY_TYPES):
            rejected.append(fix)
            continue
        for k, v in changes.items():
            rows[i][_FIELD_INDEX[k]] = v
        updates.append({"row": fix["row"], "cells": {COLUMN_OF[k]: _literal(v) for k, v in changes.items()}})
    rows_after = [r for n, r in enumerate(rows, first_row) if n not in deletes]
    return {"updates": updates, "deletes": sorted(deletes), "rows_after": rows_after, "rejected": rejected}


def apply_fixes(plan: dict, service=None) -> None:
    """Write cell updates first, then delete rows bottom-up so row numbers stay valid.

    Touch # and the Contacts counts are formulas over ranges, so they follow the deletes.
    USER_ENTERED so a date is stored as a date: Last touch (MAXIFS) ignores text.
    """
    service = service or tools._sheets_service()
    sheets = service.spreadsheets()
    spreadsheet_id = os.environ["SPREADSHEET_ID"]
    if plan["updates"]:
        sheets.values().batchUpdate(spreadsheetId=spreadsheet_id, body={
            "valueInputOption": "USER_ENTERED",
            "data": [{"range": f"{SHEET}!{col}{u['row']}", "values": [[v]]}
                     for u in plan["updates"] for col, v in u["cells"].items()],
        }).execute()
    if plan["deletes"]:
        sheet_id = tools._sheet_id(SHEET)
        sheets.batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": [
            {"deleteDimension": {"range": {"sheetId": sheet_id, "dimension": "ROWS",
                                           "startIndex": row - 1, "endIndex": row}}}
            for row in sorted(plan["deletes"], reverse=True)
        ]}).execute()


def entries_from_gmail(contact_id: str, messages: list, channel: str = "Email") -> list:
    """Turn gmail_client.get_thread() messages into Touch entries."""
    entries = []
    for m in messages:
        message = m["body"]
        for name in m.get("attachments", []):
            message += "\n[Attached Resume]" if "resume" in name.lower() else f"\n[Attached: {name}]"
        entries.append({
            "date": (m["date"] or "")[:10],
            "contact_id": contact_id,
            "channel": channel,
            "entry_type": m["direction"],
            "subject": m["subject"],
            "message": message.strip() or NO_TEXT,
        })
    return entries
