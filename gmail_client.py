"""Read-only Gmail access: find threads with a contact, and fetch one thread."""
import base64
import html
import re
from datetime import datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from functools import lru_cache
from html.parser import HTMLParser

from googleapiclient.discovery import build

from tools import get_google_credentials


@lru_cache(maxsize=None)
def _gmail_service():
    """One service per process: --all fetches every thread of every contact."""
    return build("gmail", "v1", credentials=get_google_credentials())


@lru_cache(maxsize=None)
def _my_address(service) -> str:
    return service.users().getProfile(userId="me").execute()["emailAddress"]


def build_query(address: str) -> str:
    """Gmail query matching mail to or from this address (any header position)."""
    address = address.strip()
    if not re.fullmatch(r"[^@\s{}()\"]+@[^@\s{}()\"]+", address):
        raise ValueError(f"Not a valid email address: {address!r}")
    return f"from:{address} OR to:{address} OR cc:{address}"


def search_threads(address: str, max_results: int = 25, service=None) -> list:
    """Return [{id, snippet}] for threads involving the address, newest first."""
    service = service or _gmail_service()
    query = build_query(address)
    threads, page_token = [], None
    while len(threads) < max_results:
        resp = service.users().threads().list(
            userId="me", q=query, maxResults=min(max_results - len(threads), 100),
            pageToken=page_token,
        ).execute()
        threads += [{"id": t["id"], "snippet": html.unescape(t.get("snippet", ""))} for t in resp.get("threads", [])]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return threads


class _TextFromHtml(HTMLParser):
    HIDDEN = ("style", "script", "title")  # their contents are never shown as message text

    def __init__(self):
        super().__init__()
        self.parts = []
        self._hidden = 0

    def handle_data(self, data):
        if not self._hidden:
            self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self._hidden += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN:
            self._hidden = max(0, self._hidden - 1)


def _html_to_text(markup: str) -> str:
    parser = _TextFromHtml()
    parser.feed(markup)
    return re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts)).strip()


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _body_and_attachments(payload: dict) -> tuple[str, list]:
    """Walk the MIME tree: prefer text/plain, fall back to text/html; list attachment names."""
    plain, html_parts, attachments = [], [], []

    def walk(part):
        if part.get("filename"):
            attachments.append(part["filename"])
        elif part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            plain.append(_decode(part["body"]["data"]))
        elif part.get("mimeType") == "text/html" and part.get("body", {}).get("data"):
            html_parts.append(_decode(part["body"]["data"]))
        for child in part.get("parts", []):
            walk(child)

    walk(payload)
    body = "\n".join(plain) if plain else _html_to_text("\n".join(html_parts))
    return body.strip(), attachments


def strip_markup(body: str) -> str:
    """Drop plain-text markdown: '<https://...>' link targets and *bold* asterisks."""
    body = re.sub(r"\s*<https?://[^>\s]+>", "", body)
    return re.sub(r"\*(\S(?:[^*]{0,200}?\S)?)\*", r"\1", body)


def strip_quoted_reply(body: str) -> str:
    """Drop the quoted earlier messages ('On ... wrote:' and '>' lines) from a reply."""
    kept = []
    for line in body.splitlines():
        if re.match(r"\s*On .+wrote:\s*$", line) or re.match(r"\s*-{2,}\s*Original Message", line):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _headers(message: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in message["payload"].get("headers", [])}


def _date(headers: dict, message: dict) -> str | None:
    """The Date header as ISO text, or Gmail's own timestamp if it is missing or unreadable."""
    try:
        return parsedate_to_datetime(headers["date"]).isoformat()
    except (KeyError, TypeError, ValueError):
        pass
    if "internalDate" not in message:
        return None
    return datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc).isoformat()


def parse_message(message: dict, my_address: str) -> dict:
    headers = _headers(message)
    body, attachments = _body_and_attachments(message["payload"])
    sender = getaddresses([headers.get("from", "")])
    sender_addr = sender[0][1].lower() if sender else ""
    return {
        "id": message["id"],
        "date": _date(headers, message),
        "from": headers.get("from", ""),
        "to": headers.get("to", ""),
        "cc": headers.get("cc", ""),
        "subject": headers.get("subject", ""),
        "direction": "sent" if sender_addr == my_address.lower() else "received",
        "body": strip_markup(strip_quoted_reply(body)),
        "attachments": attachments,
    }


def get_thread(thread_id: str, service=None) -> list:
    """Return the thread's messages oldest first, each with direction sent/received."""
    service = service or _gmail_service()
    my_address = _my_address(service)
    thread = service.users().threads().get(userId="me", id=thread_id, format="full").execute()
    messages = [parse_message(m, my_address) for m in thread.get("messages", [])]
    return sorted(messages, key=lambda m: m["date"] or "")
