import json
import os
import re
from datetime import date
from functools import lru_cache
from html.parser import HTMLParser

from curl_cffi import requests as cffi_requests
from curl_cffi.requests.exceptions import Timeout
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

load_dotenv()

SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]  # read + write
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]  # read only: never sends or edits
GOOGLE_SCOPES = SHEETS_SCOPES + GMAIL_SCOPES
CLIENT_FILE = "credentials.json"  # OAuth client ID (Desktop app) from Google Cloud
TOKEN_FILE = "token.json"  # created after your first sign-in; reused afterwards
SIGN_IN_TIMEOUT = 300  # seconds to wait for "Allow" in the browser, so no run can wait forever
ROLES_SHEET = "Roles"  # the tab with one row per role


# --- Google auth ------------------------------------------------------------

def get_google_credentials() -> Credentials:
    """Load saved OAuth credentials, refreshing or signing in via browser if needed."""
    creds = None
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE) as f:
            granted = set(json.load(f).get("scopes") or [])
        # Check the scopes actually granted: Credentials would just echo the ones we pass in.
        if set(GOOGLE_SCOPES) <= granted:
            creds = Credentials.from_authorized_user_file(TOKEN_FILE, GOOGLE_SCOPES)
        # else: token predates Gmail, so fall through and consent again
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if os.environ.get("NO_BROWSER_AUTH") == "1":  # scheduled run: nobody to click "Allow"
            raise RuntimeError(
                "Google sign-in is missing or expired. Delete token.json and run "
                "a command by hand to sign in again."
            )
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_FILE, GOOGLE_SCOPES)
        creds = flow.run_local_server(port=0, timeout_seconds=SIGN_IN_TIMEOUT)  # opens your browser
    with open(TOKEN_FILE, "w") as f:
        f.write(creds.to_json())
    return creds


# --- Tool implementations -------------------------------------------------

def _sheets_service():
    return build("sheets", "v4", credentials=get_google_credentials())


def _col_letters(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA"""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def read_sheet(range: str) -> str:
    """Read a range of cells from the project spreadsheet and return them as JSON rows."""
    result = (
        _sheets_service()
        .spreadsheets()
        .values()
        .get(spreadsheetId=os.environ["SPREADSHEET_ID"], range=range)
        .execute()
    )
    return json.dumps(result.get("values", []))


def set_date_checked(cell: str) -> str:
    """Write today's date (YYYY-MM-DD) into column A of the row containing `cell`.

    `cell` is a full address like 'Roles!C4'. Returns the date written.
    """
    sheet, ref = cell.split("!")
    row = re.sub(r"\D", "", ref)
    today = date.today().isoformat()
    # USER_ENTERED lets Sheets treat it as a date
    _write_cell(f"'{sheet}'!A{row}", today, "USER_ENTERED")
    return today


OVERWRITE_PREFIX = "Overwrote Role:"  # column D text recording a replaced title
PASSED_MESSAGE = "Passed checks"  # column D text when a row passes every check
NO_LINK_MESSAGE = "No link to check"  # column D text for rows that have nothing to check
DEFAULT_STATUS = "Not contacted"  # what a blank Status becomes
CHECKABLE_STATUSES = {"", "not contacted", "contacted"}  # Status values worth checking
NO_LINK_ROLES = {"no roles", "no relevant roles"}  # Role text meaning "nothing posted"


def error_for(result: dict) -> str:
    """Return the error text for a check_url result, or "" if the result is understood.

    Anything we don't have a rule for counts as an error, so it never passes silently.
    """
    if not result["ok"]:
        return f"Check failed: HTTP {result['status']}"
    if result["title_match"] is None:
        return "Unknown: page loaded (HTTP 200) but no title was found to compare"
    if result["title_match"] in (True, False):  # False is corrected via set_title
        return ""
    return f"Unknown result: {result}"


def should_check(status: str) -> bool:
    """True if a row's Status (column E) is blank, 'Not contacted' or 'Contacted'."""
    return " ".join(status.lower().split()) in CHECKABLE_STATUSES


def rows_with_blank_status(rows: list, first_row: int = 2) -> list:
    """Row numbers that have a Company (column B) but a blank Status (column E)."""
    found = []
    for number, row in enumerate(rows, first_row):
        company = row[1].strip() if len(row) > 1 else ""
        status = row[4].strip() if len(row) > 4 else ""
        if company and not status:
            found.append(number)
    return found


def set_status(row_numbers: list, status: str = DEFAULT_STATUS, sheet: str = ROLES_SHEET) -> None:
    """Write `status` to column E of each row in one request (values only)."""
    if not row_numbers:
        return
    _sheets_service().spreadsheets().values().batchUpdate(
        spreadsheetId=os.environ["SPREADSHEET_ID"],
        body={
            "valueInputOption": "RAW",
            "data": [
                {"range": f"'{sheet}'!E{n}", "values": [[status]]} for n in row_numbers
            ],
        },
    ).execute()


def fill_blank_statuses() -> list:
    """Set every blank Status to 'Not contacted'. Returns the row numbers changed."""
    blank = rows_with_blank_status(json.loads(read_sheet(f"{ROLES_SHEET}!A2:E")))
    set_status(blank)
    return blank


def row_of(cell: str) -> int:
    """Row number of a cell address like 'Roles!C5' -> 5."""
    return int(re.sub(r"\D", "", cell.split("!")[1]))


def read_statuses() -> dict:
    """Map row number -> Status text (column E); blank cells are ''."""
    values = json.loads(read_sheet(f"{ROLES_SHEET}!E2:E"))
    return {number: (row[0] if row else "") for number, row in enumerate(values, 2)}


def rows_without_links(rows: list, linked_rows: set, first_row: int = 2) -> list:
    """Row numbers whose Role says 'No Roles'/'No Relevant Roles' and has no hyperlink.

    `rows` is the sheet values from `first_row` down; `linked_rows` are the row
    numbers whose Role cell has a hyperlink.
    """
    found = []
    for number, row in enumerate(rows, first_row):
        role = row[2] if len(row) > 2 else ""
        if " ".join(role.lower().split()) in NO_LINK_ROLES and number not in linked_rows:
            found.append(number)
    return found


def mark_no_link_rows(sheet: str = ROLES_SHEET, only_rows=None) -> list:
    """Write NO_LINK_MESSAGE to column D of every 'No Roles' row with no link.

    `only_rows` (e.g. range(33, 66)) limits it to those row numbers.
    Returns the row numbers that matched.
    """
    rows = json.loads(read_sheet(f"{sheet}!A2:D"))
    linked = {int(re.sub(r"\D", "", l["cell"].split("!")[1])) for l in json.loads(read_hyperlinks(f"{sheet}!C2:C"))}
    matched = [n for n in rows_without_links(rows, linked) if only_rows is None or n in only_rows]
    for number in matched:
        row = rows[number - 2]
        if len(row) > 3 and row[3] == NO_LINK_MESSAGE:
            continue  # already marked
        set_error(f"{sheet}!C{number}", NO_LINK_MESSAGE)
    return matched


def set_error(cell: str, message: str) -> None:
    """Write `message` into column D (Error) of the row containing `cell`.

    An empty `message` clears it, so a stale error doesn't outlive a passing check.
    """
    sheet, ref = cell.split("!")
    row = re.sub(r"\D", "", ref)
    d_cell = f"'{sheet}'!D{row}"
    if not message or message == PASSED_MESSAGE:  # keep the record of an overwritten title
        current = (
            _sheets_service()
            .spreadsheets()
            .values()
            .get(spreadsheetId=os.environ["SPREADSHEET_ID"], range=d_cell)
            .execute()
            .get("values", [[""]])
        )
        if current[0] and current[0][0].startswith(OVERWRITE_PREFIX):
            return
    if not message:
        _write_cell(d_cell, "", "RAW")  # clearing: nothing left to style
    else:
        _write_error_cell(sheet, int(row), message)


BLACK = {"red": 0, "green": 0, "blue": 0}
# Fields that make text black and not underlined (blue + underline is link styling)
PLAIN_TEXT_FIELDS = (
    "userEnteredFormat.textFormat.foregroundColor,"
    "userEnteredFormat.textFormat.foregroundColorStyle,"
    "userEnteredFormat.textFormat.underline"
)
PLAIN_TEXT_FORMAT = {
    "textFormat": {
        "foregroundColor": BLACK,
        "foregroundColorStyle": {"rgbColor": BLACK},
        "underline": False,
    }
}


@lru_cache(maxsize=None)
def _sheet_id(sheet: str) -> int:
    meta = (
        _sheets_service()
        .spreadsheets()
        .get(spreadsheetId=os.environ["SPREADSHEET_ID"], fields="sheets.properties(sheetId,title)")
        .execute()
    )
    return next(s["properties"]["sheetId"] for s in meta["sheets"] if s["properties"]["title"] == sheet)


def _write_error_cell(sheet: str, row: int, message: str) -> None:
    """Write `message` to column D of `row` as plain black text with no underline."""
    _sheets_service().spreadsheets().batchUpdate(
        spreadsheetId=os.environ["SPREADSHEET_ID"],
        body={
            "requests": [
                {
                    "updateCells": {
                        "range": {
                            "sheetId": _sheet_id(sheet),
                            "startRowIndex": row - 1,
                            "endRowIndex": row,
                            "startColumnIndex": 3,  # column D
                            "endColumnIndex": 4,
                        },
                        "rows": [
                            {
                                "values": [
                                    {
                                        "userEnteredValue": {"stringValue": message},
                                        "userEnteredFormat": PLAIN_TEXT_FORMAT,
                                    }
                                ]
                            }
                        ],
                        "fields": "userEnteredValue," + PLAIN_TEXT_FIELDS,
                    }
                }
            ]
        },
    ).execute()


def format_error_column(sheet: str = ROLES_SHEET, first_row: int = 2, last_row: int = 1000) -> None:
    """Restyle existing Error-column (D) cells as black, non-underlined text."""
    _sheets_service().spreadsheets().batchUpdate(
        spreadsheetId=os.environ["SPREADSHEET_ID"],
        body={
            "requests": [
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": _sheet_id(sheet),
                            "startRowIndex": first_row - 1,
                            "endRowIndex": last_row,
                            "startColumnIndex": 3,
                            "endColumnIndex": 4,
                        },
                        "cell": {"userEnteredFormat": PLAIN_TEXT_FORMAT},
                        "fields": PLAIN_TEXT_FIELDS,
                    }
                }
            ]
        },
    ).execute()


def set_title(cell: str, title: str) -> None:
    """Replace the text of `cell` (e.g. 'Roles!C5') with `title`, keeping its hyperlink.

    A plain values.update clears the cell's link, so read the existing link first
    and write it back together with the new text.
    """
    service = _sheets_service()
    sheet_id_ = os.environ["SPREADSHEET_ID"]
    info = (
        service.spreadsheets()
        .get(
            spreadsheetId=sheet_id_,
            ranges=[cell],
            fields=(
                "sheets(properties.sheetId,data(startRow,startColumn,"
                "rowData.values(hyperlink,userEnteredFormat.textFormat.link)))"
            ),
        )
        .execute()
    )
    sheet = info["sheets"][0]
    grid = sheet["data"][0]
    old = grid.get("rowData", [{}])[0].get("values", [{}])[0]
    url = old.get("userEnteredFormat", {}).get("textFormat", {}).get("link", {}).get(
        "uri"
    ) or old.get("hyperlink")

    new_cell = {"userEnteredValue": {"stringValue": title}}  # string, never a formula
    fields = "userEnteredValue"
    if url:
        new_cell["userEnteredFormat"] = {"textFormat": {"link": {"uri": url}}}
        fields += ",userEnteredFormat.textFormat.link"

    row, col = grid.get("startRow", 0), grid.get("startColumn", 0)
    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id_,
        body={
            "requests": [
                {
                    "updateCells": {
                        "range": {
                            "sheetId": sheet["properties"]["sheetId"],
                            "startRowIndex": row,
                            "endRowIndex": row + 1,
                            "startColumnIndex": col,
                            "endColumnIndex": col + 1,
                        },
                        "rows": [{"values": [new_cell]}],
                        "fields": fields,
                    }
                }
            ]
        },
    ).execute()


def _write_cell(a1_range: str, value: str, input_option: str) -> None:
    (
        _sheets_service()
        .spreadsheets()
        .values()
        .update(
            spreadsheetId=os.environ["SPREADSHEET_ID"],
            range=a1_range,
            valueInputOption=input_option,
            body={"values": [[value]]},
        )
        .execute()
    )


def read_hyperlinks(range: str) -> str:
    """Return every cell with a hyperlink in the range as [{cell, text, url}]."""
    result = (
        _sheets_service()
        .spreadsheets()
        .get(
            spreadsheetId=os.environ["SPREADSHEET_ID"],
            ranges=[range],
            fields=(
                "sheets(properties.title,data(startRow,startColumn,"
                "rowData.values(formattedValue,hyperlink,textFormatRuns.format.link)))"
            ),
        )
        .execute()
    )
    links = []
    for sheet in result.get("sheets", []):
        title = sheet["properties"]["title"]
        for grid in sheet.get("data", []):
            row0, col0 = grid.get("startRow", 0), grid.get("startColumn", 0)
            for r, row in enumerate(grid.get("rowData", [])):
                for c, cell in enumerate(row.get("values", [])):
                    url = cell.get("hyperlink")
                    if not url:  # partially-linked rich text: take the first link run
                        for run in cell.get("textFormatRuns", []):
                            url = run.get("format", {}).get("link", {}).get("uri")
                            if url:
                                break
                    if url:
                        links.append(
                            {
                                "cell": f"{title}!{_col_letters(col0 + c)}{row0 + r + 1}",
                                "text": cell.get("formattedValue", ""),
                                "url": url,
                            }
                        )
    return json.dumps(links)


class _TitleParser(HTMLParser):
    """Collects the og:title meta tag and the <title> tag text."""

    def __init__(self):
        super().__init__()
        self.og_title = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property") == "og:title":
            self.og_title = attrs.get("content")
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


DEAD_TITLE_PREFIXES = ("not found", "page not found")  # what a removed posting's page is titled


def is_dead_title(title: str) -> bool:
    """True if a page title says the posting is gone, e.g. 'Not found - Umbrella'."""
    return _normalize(title or "").startswith(DEAD_TITLE_PREFIXES)


def _fetch(url: str):
    # impersonate="chrome" makes the connection look like a real Chrome browser,
    # which gets past many bot filters that block Python's default fingerprint.
    return cffi_requests.get(url, impersonate="chrome", timeout=15, allow_redirects=True)


def check_url(url: str, expected_title: str) -> str:
    """Fetch a URL; report HTTP status and whether the page title contains expected_title.

    A timeout is tried once more. A second timeout is raised, for the caller to record.
    """
    try:
        resp = _fetch(url)
    except Timeout:
        resp = _fetch(url)
    status = resp.status_code  # 404, 403, 500, ... don't raise; only network errors do
    found_title = None
    if status == 200:  # never read a title off an error page
        parser = _TitleParser()
        parser.feed(resp.text[:1_000_000])
        found_title = (parser.og_title or parser.title).strip() or None

    title_match = None  # None = couldn't check (non-200 or no title on the page)
    if found_title:
        title_match = _normalize(expected_title) in _normalize(found_title)
    return json.dumps(
        {
            "url": url,
            "status": status,
            "ok": status == 200,
            "expected_title": expected_title,
            "found_title": found_title,
            "title_match": title_match,
            "dead_posting": bool(found_title) and is_dead_title(found_title),
        }
    )


# --- Tool definitions (what Claude sees) -----------------------------------

TOOLS = [
    {
        "name": "read_sheet",
        "description": (
            "Read cell values from the user's job-search Google Sheet. Returns a JSON "
            "array of rows, each row an array of cell values. Hyperlinked cells show "
            "only their display text; use read_hyperlinks to get the URLs."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "range": {
                    "type": "string",
                    "description": "A1 notation, e.g. 'Roles!A1:F50' or just 'Roles'",
                },
            },
            "required": ["range"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_hyperlinks",
        "description": (
            "Get the hyperlinks in a range of the user's job-search Google Sheet. "
            "Returns a JSON array of {cell, text, url} for each cell that contains a "
            "link (cells without links are omitted)."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "range": {
                    "type": "string",
                    "description": "A1 notation, e.g. 'Roles!A2:A100'",
                },
            },
            "required": ["range"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_url",
        "description": (
            "Check whether a job posting is still live. Fetches the URL and reports "
            "its HTTP status (ok = 200), the title found on the page, and title_match: "
            "whether that title contains the expected job title. title_match is null "
            "if the page had no title or wasn't a 200. dead_posting is true when the "
            "page is titled 'Not found', which means the posting was removed."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full URL including https://"},
                "expected_title": {
                    "type": "string",
                    "description": "The job title recorded in the spreadsheet (Role column)",
                },
            },
            "required": ["url", "expected_title"],
            "additionalProperties": False,
        },
    },
]

TOOL_FUNCTIONS = {
    "read_sheet": read_sheet,
    "read_hyperlinks": read_hyperlinks,
    "check_url": check_url,
}


def run_tool(name: str, tool_input: dict) -> tuple[str, bool]:
    """Run a tool by name. Returns (result_text, is_error)."""
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        return f"Unknown tool: {name}", True
    try:
        return func(**tool_input), False
    except Exception as e:  # report failures to Claude so it can recover or explain
        return f"{type(e).__name__}: {e}", True
