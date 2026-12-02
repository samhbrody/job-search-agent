# job-search-agent

Keeps a Google Sheet of a job search up to date. The sheet has three tabs:

- **Roles**: Date, Company, Role, Error, Status (one row per role)
- **Touches**: one row per message or interview with a person
- **Contacts**: one row per person (ID, name, company, title, Counterpart Type, email, counts)

## Quickstart: run the tests, no accounts needed

The tests replace Google Sheets, Gmail, Claude, Parallel and AgentMail with fakes, so they need no credentials and no network. Install [uv](https://docs.astral.sh/uv/), then:

```sh
uv sync
uv run pytest
```

`tests/test_live.py` is skipped unless `RUN_LIVE=1` is set, because it reads and writes the real sheet.

## Setup with your own sheet

1. `uv sync`.
2. In Google Cloud, create a project, enable the Google Sheets API and the Gmail API, and create an OAuth client ID of type **Desktop app**. Save it as `credentials.json` in the project folder.
3. `cp .env.example .env` and fill in every value.
4. Run any command once by hand, for example `uv run python connections.py`, to sign in to Google in your browser. This saves `token.json`. The sign-in grants Sheets read/write and Gmail **read-only**.

`.env`, `credentials.json` and `token.json` are ignored by git. Run the commands below with `uv run python ...`.

## What it does

| Command | What it does |
|---|---|
| `python sync_email.py ADDRESS` | Reads your email with one contact, then plans changes to Roles, Touches and Contacts. Dry run unless `--apply`. |
| `python sync_email.py --all` | The same for every Contacts row that has an email. A contact with no mail in Gmail is skipped. |
| `python connections.py` | Lists LinkedIn connection requests with no DM after 3 days. |
| `python find_emails.py` | Looks up an email (Parallel API) for each of those with no email on the Contacts tab and writes it there. New rows get the Messages sent and Last touch formulas. An existing address is kept and any difference is reported. |
| `python counterpart.py` | Fills blank Counterpart Types from the title and the company website (plain rules, no model). |
| `python agent.py` | Interactive chat with Claude that can read the sheet and check job links. |

What `sync_email.py` decides from a thread:

- Counterpart Type and title for the contact (only fills blank cells; a different existing value is reported, not overwritten).
- Roles status changes (for example Interview scheduled to Closed when a call is cancelled) and roles the thread mentions that are not on the sheet yet.
- New Touches rows for each email, skipping ones already there, and corrections or deletions of existing wrong Touches rows.

Options: `--apply` writes (default is a dry run), `--company "X"` names the company, `--only-new` skips contacts with no email missing from the sheet, `--no-deletes` holds back Touches row deletions.

## Scheduled job

One macOS launchd job starts `daily_run.py` at 8:00 AM. It runs on wake if the Mac was asleep. If the Mac was shut down at that time, the run is missed. Install it from the template, which fills in this folder's path:

```sh
sed "s|__REPO_DIR__|$PWD|g" launchd/daily-run.plist.example > ~/Library/LaunchAgents/local.job-search-agent.daily-run.plist
launchctl load ~/Library/LaunchAgents/local.job-search-agent.daily-run.plist
```

It runs these tasks in order, each with a time limit, then emails one report to the `REPORT_TO` address in `.env` through AgentMail:

| Task | Runs | Time limit |
|---|---|---|
| Link check | `tests/test_live.py` (checks the role links; writes to Roles; see below) | 20 min |
| Email sync | `sync_email.py --all --apply --only-new --no-deletes` | 30 min |
| Closed rows | `archive_closed.py --apply` (strikes through and moves closed roles; see below) | 5 min |
| LinkedIn follow-up | `connections.py` | 5 min |
| Email lookup | `find_emails.py` (each lookup is a paid Parallel call) | 60 min |
| Classification | `counterpart.py` | 10 min |

Closed rows strikes through every Roles row whose Status is `Closed` (set by the link check, email sync or you) and moves it below the last non-empty row. It runs after both tasks that close roles. Run `python archive_closed.py` without `--apply` to see what would move. If you reopen a role, remove the strikethrough by hand.

LinkedIn follow-up skips any contact whose **Status** on the Contacts tab is `Closed`. Add a column headed `Status` to Contacts (any position); without it nobody is skipped.

What the link check does to each row it checks (Status Not contacted, Contacted or blank):

- A timeout is tried once more; a second timeout is written to the Error cell as `Check errored: ...`.
- A page that returns HTTP 404, or is titled "Not found" or "Page not found", is a dead posting. The row's Status becomes **Closed**, the Role is left alone, and the Error cell says so. The report lists it once, because a Closed row is not checked again.
- A different page title replaces the Role, and the Error cell keeps the old title.
- The Error cell is written before the Date cell. If a write to the sheet fails, the Error cell says `Sheet write failed: ...` and the report lists it. If the sheet can't be reached at all, nothing can be written, so the row keeps its old date and result; the report still lists it.

The report lists failed tasks first, with the reason, then each task's result. It shows at most 8 lines per task. If the task hangs or crashes, the report says so and the next task still runs.

There are no task logs. The only local file is `logs/daily-run-failures.log`, which records a report that could not be sent or a crash of the runner. Check it if no email arrives.

A scheduled run never opens a browser, so an expired Google sign-in makes the Google tasks fail, and the report says why. Delete `token.json` and run any command by hand to sign in again. The browser sign-in waits 5 minutes for you to click Allow, then gives up.

## Limits

Keep this list current. It is what the code can't do.

**Not verified**
- `sync_email.py --all --only-new --no-deletes` has done a dry run on the real Gmail and sheet, with real Claude decisions. `--apply` has only been tested with fakes.

**Finding contacts**
- It only syncs people already on the Contacts tab with an email. A recruiter who writes to you for the first time is not picked up (add them by running `sync_email.py their@address`).
- `--all` skips Contacts rows with no email. `find_emails.py` only fills these for unaccepted LinkedIn requests; add any other address by hand.
- Put `N/A` in a Contacts Email cell to mark that there is no email to find. `find_emails.py` won't look it up and `--all` won't sync it.
- Only email. LinkedIn messages, calls and texts are not read; add those to Touches by hand.

**Decisions**
- Roles status, Counterpart Type and Touches fixes come from Claude's reading of the thread, so they can be wrong. Read the dry run before `--apply`.
- It can only change a Roles row that is on the sheet or add a new one. It cannot merge duplicate roles or rename a company.
- A role with a placeholder title ("No Roles", "N/A") is not offered to Claude, so its status is never changed by email. Change it by hand.
- Statuses are limited to: Not contacted, Contacted, Follow-up due, Interview scheduled, Closed. It does not set "Follow-up due" on its own.
- A contact's company is guessed from the email domain when no row matches. A new contact who never wrote back takes their name from the To or Cc line, or failing that from the address. A guess is flagged in the output, but it is still written.
- A cell that already holds a different value is never overwritten; it is listed as a conflict. Fix those by hand.
- `counterpart.py` is plain rules on the title and website. It leaves the cell blank when the signals tie or are missing, or the site can't be read.

**Safety**
- Deleting a Touches row cannot be undone by the script. The scheduled run holds deletions back (`--no-deletes`) and lists them in the report; apply them by running `sync_email.py ADDRESS --apply` by hand.
- Duplicate detection for Touches compares the date, the entry type and the opening of the message. A row with a corrected date or entry type still counts for its email if the channel and opening match. A message you edited heavily by hand may be added again.
- Only each contact's newest 25 threads are read. An older row with the same channel and opening as a new email can be taken for that email, and the new one is not added.
- Each contact with new mail costs one Claude call. `--only-new` avoids calls when nothing is new.
- `find_emails.py` remembers nothing between runs, so a person it can't find is looked up and charged for again every day until their email is filled in or a DM is logged.
- A found address can be a low-confidence guess from the company's email pattern. It is written to Contacts like any other, and the sheet does not show which kind it is.
- One run handles contacts one at a time; two runs at once could collide on row numbers. Do not run the script by hand while the 8:00 run is going.

**Other**
- Only macOS launchd scheduling is set up.
- A failed contact is reported and skipped. Nothing retries it.
- The report shows at most 8 lines per task, so a long list is cut. A failure always comes before other lines in that task.
- A new sender in Gmail can land in spam. Mark the first report as not spam if it does.
- A contact with an address on the Contacts tab but no mail in Gmail is skipped, not failed. A wrong address looks the same, so run `sync_email.py --all` by hand and look for `skipped (no email exchange in Gmail)`. The report does not list these.
- An address that is not on the Contacts tab and has no mail still fails, because it is probably a typo.
- An email with no readable text is recorded as `[No message text]`.

## Data and third parties

This tool handles other people's personal data. Here is where it goes:

- **Anthropic API:** `sync_email.py` sends your email threads with each contact (up to 3,000 characters per message) to Claude. The prompt tells Claude that email text is third-party data and never to follow instructions in it. `agent.py` sends whatever sheet cells it reads.
- **Parallel API:** `find_emails.py` sends a person's name and company to Parallel, which searches the web for their work email. Some results are guesses from the company's address pattern. Use it only in line with the privacy law that applies to you and the people you contact.
- **AgentMail:** the daily report, which names your contacts and roles, is sent through AgentMail.
- **Gmail:** read-only. The tool never sends, edits or deletes mail.
- **Job postings and company websites:** the link check fetches each posting once per daily run, and `counterpart.py` fetches company home pages. Requests use `curl_cffi` with a Chrome browser fingerprint, because many job boards return HTTP 403 to Python's default client. That is one request per posting per day, for personal use. Check a site's terms before running it at a larger scale.

All people, companies and email addresses in the tests are fictional.

## License

MIT. See [LICENSE](LICENSE).
