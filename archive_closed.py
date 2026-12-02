"""Strike through every Closed row on the Roles tab and move it to the bottom.

"Closed" is the Status in column E, whoever set it: the link check, the email
sync or you. "Bottom" is below the last row with anything in columns A to Z.
Rows already there stay put, so running this again moves nothing.

Run this only when nothing else is writing to Roles by row number.
Without --apply it only prints what it would do.
"""
import json
import os
import sys

import tools

FIRST_ROW = 2
COMPANY, ROLE, STATUS = 1, 2, 4


def _is_closed(row: list) -> bool:
    return len(row) > STATUS and row[STATUS].strip().lower() == "closed"


def _is_empty(row: list) -> bool:
    return not any(str(value).strip() for value in row)


def plan(rows: list) -> dict:
    """Work out what to change. `rows` are the Roles values from row 2 down.

    Returns the closed row numbers, the last non-empty row number, the rows to
    move (with old and new numbers) and `renumbered`: old -> new for every row
    whose number changes.
    """
    numbered = list(enumerate(rows, FIRST_ROW))
    filled = [number for number, row in numbered if not _is_empty(row)]
    last = filled[-1] if filled else FIRST_ROW - 1
    closed = [number for number, row in numbered if _is_closed(row)]

    settled = set()  # closed rows with nothing but closed or empty rows below them
    for number, row in reversed(numbered[:last - FIRST_ROW + 1]):
        if _is_closed(row):
            settled.add(number)
        elif not _is_empty(row):
            break
    moving = [number for number in closed if number not in settled]

    order = [n for n in range(FIRST_ROW, last + 1) if n not in moving] + moving
    renumbered = {old: new for new, old in enumerate(order, FIRST_ROW) if old != new}
    moved = [
        {"company": rows[n - FIRST_ROW][COMPANY], "role": rows[n - FIRST_ROW][ROLE], "from": n, "to": renumbered[n]}
        for n in moving
    ]
    return {"closed": closed, "last": last, "moved": moved, "renumbered": renumbered}


def requests(changes: dict, sheet_id: int) -> list:
    """Sheets API requests for a plan. Order matters: strike through first, while row numbers are unchanged."""
    strike = [
        {"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": n - 1, "endRowIndex": n},
            "cell": {"userEnteredFormat": {"textFormat": {"strikethrough": True}}},
            "fields": "userEnteredFormat.textFormat.strikethrough",
        }}
        for n in changes["closed"]
    ]
    moves = []
    for already_moved, move in enumerate(changes["moved"]):
        start = move["from"] - 1 - already_moved  # each earlier move pulled this row up by one
        moves.append({"moveDimension": {
            "source": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": start, "endIndex": start + 1},
            "destinationIndex": changes["last"],
        }})
    return strike + moves


def main(argv: list) -> None:
    apply = "--apply" in argv
    changes = plan(json.loads(tools.read_sheet(f"{tools.ROLES_SHEET}!A{FIRST_ROW}:Z")))
    if apply and changes["closed"]:
        tools._sheets_service().spreadsheets().batchUpdate(  # one request: all of it happens, or none
            spreadsheetId=os.environ["SPREADSHEET_ID"],
            body={"requests": requests(changes, tools._sheet_id(tools.ROLES_SHEET))},
        ).execute()
    print(json.dumps({"applied": apply, "moved": changes["moved"], "renumbered": changes["renumbered"]}, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
