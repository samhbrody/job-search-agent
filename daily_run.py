"""Run every daily task in order, then email a one-page report of what happened.

Each task runs in its own process with a time limit, so one crash or hang is
reported and the rest still run. Only a failed send leaves a local record: one
line on stderr, which launchd adds to logs/daily-run-failures.log.
"""
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from agentmail import AgentMail
from agentmail.inboxes.types import CreateInboxRequest
from dotenv import load_dotenv

INBOX_CLIENT_ID = "job-search-daily-report"  # the same id returns the same inbox on every run
MAX_ITEMS = 8  # per task, to keep the email to one page
MAX_LINE_CHARS = 400  # long enough for a full reason; only a runaway line is cut


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def summarize_links(out: str) -> tuple:
    text = out.strip().splitlines()
    totals = re.sub(r"\s+in [\d.]+s.*$", "", text[-1]).strip("= ")
    problems = []
    for line in text:
        if not line.startswith(("FAILED ", "ERROR ")):
            continue
        cell = re.search(r"\[([^\]]+)\] - (?:AssertionError: )?(.+)", line)
        problems.append(f"{cell[1]}: {cell[2]}" if cell else line.split(" - ", 1)[-1])
    return [totals] + problems, bool(problems)


def summarize_sync(out: str) -> tuple:
    failures, notes = [], []
    address, contacts, rows = "", 0, 0
    for raw in out.splitlines():
        line = raw.strip()
        if line.startswith("FAILED to start: "):
            failures.append(line.removeprefix("FAILED to start: "))
        elif line.startswith("FAILED: "):
            failures.append(f"{address}: {line.removeprefix('FAILED: ')}")
        elif line.startswith("== "):
            address = line.removeprefix("== ")
        elif added := re.match(r"Touches: (\d+) to add", line):
            contacts += 1
            rows += int(added[1])
        elif line.startswith(("conflict,", "guessed from")):
            notes.append(f"{address}: {line}")
        elif line.startswith(("Roles ", "Touches row", "Touches fix")):
            notes.append(line)
    totals = []
    if contacts:
        totals = [f"{_plural(contacts, 'contact')} with new mail, {_plural(rows, 'Touches row')} added"]
    elif not failures:
        totals = ["No new mail"]
    return failures + totals + notes, bool(failures)


def summarize_linkedin(out: str) -> tuple:
    people = json.loads(out)
    if not people:
        return ["No follow-ups due"], False
    return [f"{len(people)} to follow up"] + [
        f"{p['person']} ({p['company']}), request sent {p['date']}" for p in people
    ], False


def summarize_lookup(out: str) -> tuple:
    decoder = json.JSONDecoder()
    text = out.strip()
    results, end = decoder.raw_decode(text)
    decoder.raw_decode(text[end:].strip())  # the second list is printed only once the sheet is written
    lines, failed = [], False
    for r in results:
        if r.get("error"):
            lines.append(f"{r['person']}: lookup failed: {r['error']}")
            failed = True
        elif r.get("email_type") == "not_found" or not r.get("email"):
            lines.append(f"{r['person']}: not found")
        elif r.get("email_type") == "pattern_guess":
            lines.append(f"{r['person']}: {r['email']} (guessed from the company's pattern)")
        else:
            lines.append(f"{r['person']}: {r['email']}")
    return lines or ["Nobody to look up"], failed


def summarize_classification(out: str) -> tuple:
    filled = ast.literal_eval(out.strip().splitlines()[-1])
    return [_plural(len(filled), "Counterpart Type") + " filled" if filled else "Nothing to fill"], False


def summarize_archive(out: str) -> tuple:
    done = json.loads(out)
    count = len(done["moved"])
    headline = f"{_plural(count, 'closed row')} moved to the bottom" if count else "No closed rows to move"
    lines = [f"{m['company']} / {m['role']}: row {m['from']} \u2192 {m['to']}" for m in done["moved"]]
    return [headline] + lines, False, {"renumbered": {int(old): new for old, new in done["renumbered"].items()}}


@dataclass
class Step:
    name: str
    args: list
    minutes: float
    summarize: Callable


STEPS = [
    Step("Link check", [sys.executable, "-m", "pytest", "tests/test_live.py", "-q", "-rfE", "--tb=no"], 20, summarize_links),
    Step("Email sync", [sys.executable, "sync_email.py", "--all", "--apply", "--only-new", "--no-deletes"], 30, summarize_sync),
    # After both tasks that close roles: it renumbers rows, which they write to by number.
    Step("Closed rows", [sys.executable, "archive_closed.py", "--apply"], 5, summarize_archive),
    Step("LinkedIn follow-up", [sys.executable, "connections.py"], 5, summarize_linkedin),
    Step("Email lookup", [sys.executable, "find_emails.py"], 60, summarize_lookup),
    Step("Classification", [sys.executable, "counterpart.py"], 10, summarize_classification),
]


def _last_line(*outputs: str) -> str:
    for output in outputs:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return ""


def run_step(step: Step) -> dict:
    """Run one task. Returns {name, ok, lines}, plus anything extra its summary hands back. Never raises."""
    try:
        done = subprocess.run(
            step.args, capture_output=True, text=True, errors="replace", timeout=step.minutes * 60,
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env={**os.environ, "NO_BROWSER_AUTH": "1", "RUN_LIVE": "1", "COLUMNS": "500"},  # wide, so pytest keeps each failure's reason
        )
    except subprocess.TimeoutExpired:
        return {"name": step.name, "ok": False, "lines": [f"Stopped after {step.minutes:g} minutes"]}
    except OSError as e:
        return {"name": step.name, "ok": False, "lines": [f"Could not start: {e}"]}
    try:
        lines, problem, *extra = step.summarize(done.stdout)
    except Exception:  # the output isn't what we expected, usually because the task crashed
        lines, problem, extra = [], False, []
    lines = [line for line in lines if line.strip()]
    ok = done.returncode == 0 and not problem
    if not lines:
        reason = _last_line(done.stderr, done.stdout) or f"Exited with code {done.returncode}"
        lines = ["Finished, but its output could not be read"] if ok else [reason]
    return {"name": step.name, "ok": ok, "lines": lines, **(extra[0] if extra else {})}


def _shorten(line: str) -> str:
    line = " ".join(line.split())
    return line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS - 3] + "..."


_STATUS = "Not contacted|Contacted|Follow-up due|Interview scheduled|Closed"
_LINK_LINE = re.compile(
    r"^[^!]+!C(?P<row>\d+): (?P<label>.+?): "
    r"(?P<why>(?:Check failed|Check errored|Dead posting|Overwrote Role|Unknown|Sheet write failed).*)$"
)
_NEW_ROLE = re.compile(rf"^Roles new: (?P<who>.+?) as (?P<status>{_STATUS}) \((?P<why>.*)\)$")
_ROLE_CHANGE = re.compile(rf"^Roles row \d+ (?P<who>.+?): (?P<was>{_STATUS}) -> (?P<now>{_STATUS}) \((?P<why>.*)\)$")
_CONFLICT = re.compile(r"^(?P<who>\S+): conflict, kept sheet value: (?P<detail>\{.*\})$")
_SYNC_TOTALS = re.compile(r"^(No new mail$|\d+ contacts? with new mail)")


def _link_item(line: str) -> list:
    """'Roles!C15: Acme / AE: Check failed: HTTP 404' becomes ['Acme / AE', '  404, posting gone (row 15)']."""
    m = _LINK_LINE.match(line)
    if not m:
        return [line]
    http = re.fullmatch(r"Check failed: HTTP (\d+)", m["why"])
    why = (f"{http[1]}, posting gone" if http[1] == "404" else f"HTTP {http[1]}") if http else m["why"]
    return [m["label"], f"  {why} (row {m['row']})"]


def _renumber(results: list) -> list:
    """Link check lines name rows as they were before closed rows moved; point them at the new numbers."""
    moved = {old: new for r in results for old, new in r.get("renumbered", {}).items()}

    def update(line: str) -> str:
        return re.sub(r"^([^!]+!C)(\d+)(?=:)", lambda m: f"{m[1]}{moved.get(int(m[2]), int(m[2]))}", line)

    return [{**r, "lines": [update(line) for line in r["lines"]]} if r["name"] == "Link check" else r for r in results]


def _sync_item(line: str, needs: list):
    """Role lines get a company heading and the reason underneath. Conflicts move to `needs` (returns None)."""
    if m := _CONFLICT.match(line):
        try:
            d = ast.literal_eval(m["detail"])
            needs.append(f"Contact conflict: {m['who']} {d['field']}. Sheet says {d['sheet']}, email says {d['new']}. Kept {d['sheet']}.")
        except Exception:
            needs.append(f"Contact conflict: {line}")
        return None
    if m := _NEW_ROLE.match(line):
        return [m["who"], f"  New role, {m['status']}", f"  {m['why']}"]
    if m := _ROLE_CHANGE.match(line):
        return [m["who"], f"  {m['was']} \u2192 {m['now']}", f"  {m['why']}"]
    return [line]


def _parse(result: dict, needs: list) -> tuple:
    """(summary shown beside the task name, items listed under it). Anything that needs the reader goes to `needs`."""
    name, lines = result["name"], result["lines"]
    if name == "Link check":
        return lines[0], [_link_item(line) for line in lines[1:]]
    if name == "LinkedIn follow-up":
        if lines[0].endswith("to follow up"):
            needs.extend(f"Follow up on LinkedIn: {line}" for line in lines[1:])
            return f"{lines[0]} (listed above)", []
        return lines[0], []
    if name == "Closed rows":
        return lines[0], [[line] for line in lines[1:]]
    if name == "Email sync":
        summary = next((line for line in lines if _SYNC_TOTALS.match(line)), "")
        items = [_sync_item(line, needs) for line in lines if line != summary]
        return summary, [item for item in items if item]
    if len(lines) == 1:
        return lines[0], []
    return "", [[line] for line in lines]


def build_report(results: list, day: str) -> tuple:
    """(subject, body). What needs the reader comes first, then failed tasks, then the rest."""
    failed = sum(not r["ok"] for r in results)
    headline = f"{failed} of {len(results)} tasks failed" if failed else f"all {len(results)} tasks succeeded"
    needs = []
    parsed = [(r, *_parse(r, needs)) for r in sorted(_renumber(results), key=lambda r: r["ok"])]
    body = [day, f"{'\u2717' if failed else '\u2713'} {headline[0].upper() + headline[1:]}"]
    if needs:
        body += ["", "NEEDS YOU"] + [f"  \u2022 {_shorten(n)}" for n in needs]
    for r, summary, items in parsed:
        body += ["", f"{'\u2713' if r['ok'] else '\u2717'} {r['name'].upper()}" + (f": {summary}" if summary else "")]
        for item in items[:MAX_ITEMS]:
            body += [""] + [("  " if i == 0 else "    ") + _shorten(line) for i, line in enumerate(item)]
        if len(items) > MAX_ITEMS:
            body += ["", f"  ...and {len(items) - MAX_ITEMS} more"]
    return f"Job search: {headline}", "\n".join(body)


def send_report(subject: str, body: str, client=None) -> None:
    """Email the report to REPORT_TO (set in .env)."""
    if client is None:
        load_dotenv()
        client = AgentMail(api_key=os.environ["AGENTMAIL_API_KEY"])
    to = os.environ.get("REPORT_TO", "").strip()
    if not to:
        raise RuntimeError("REPORT_TO is not set. Add the address for the daily report to .env.")
    inbox = client.inboxes.create(request=CreateInboxRequest(client_id=INBOX_CLIENT_ID, display_name="Job Search Agent"))
    client.inboxes.messages.send(inbox.inbox_id, to=to, subject=subject, text=body)


def main() -> int:
    results = [run_step(step) for step in STEPS]
    subject, body = build_report(results, datetime.now().strftime("%A, %-d %B"))
    try:
        send_report(subject, body)
    except Exception as e:
        reason = " ".join(f"{type(e).__name__}: {e}".split())
        print(f"{datetime.now().isoformat(timespec='seconds')} report not sent: {reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
