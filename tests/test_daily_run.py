import json
import sys
from types import SimpleNamespace

import pytest

import daily_run as dr


def script(code):
    return [sys.executable, "-c", code]


def step(code, summarize=lambda out: ([out.strip()], False), minutes=1):
    return dr.Step("Task", script(code), minutes, summarize)


# --- running a task ---------------------------------------------------------

def test_a_task_that_exits_0_is_a_success_with_its_summary():
    assert dr.run_step(step("print('2 filled')")) == {"name": "Task", "ok": True, "lines": ["2 filled"]}


def test_a_crash_is_a_failure_that_gives_the_last_error_line():
    def unreadable(out):
        raise ValueError("nothing printed")

    result = dr.run_step(step("raise RuntimeError('Google sign-in is missing')", unreadable))
    assert result["ok"] is False
    assert result["lines"] == ["RuntimeError: Google sign-in is missing"]


def test_a_task_that_hangs_is_stopped_and_reported_as_failed():
    result = dr.run_step(dr.Step("Task", script("import time; time.sleep(30)"), 0.01, lambda out: ([], False)))
    assert result["ok"] is False
    assert "Stopped after" in result["lines"][0]


def test_a_summary_that_reports_a_problem_fails_the_task_despite_exit_0():
    assert dr.run_step(step("print('x')", lambda out: (["lookup failed"], True)))["ok"] is False


def test_exit_0_with_unreadable_output_still_counts_as_a_success():
    def unreadable(out):
        raise ValueError("bad output")

    result = dr.run_step(step("print('x')", unreadable))
    assert result["ok"] is True and "could not be read" in result["lines"][0]


def test_a_missing_program_is_reported_and_does_not_stop_the_run():
    result = dr.run_step(dr.Step("Task", ["/no/such/program"], 1, lambda out: ([], False)))
    assert result["ok"] is False and result["lines"]


# --- reading each task's output --------------------------------------------

def test_link_check_all_passing():
    assert dr.summarize_links("......\n6 passed, 1 skipped in 12.31s\n") == (["6 passed, 1 skipped"], False)


def test_link_check_names_each_failed_link_and_why():
    out = (
        "FAILED tests/test_live.py::test_listing_is_live_and_title_matches[Roles!C5] - "
        "AssertionError: Page returned 404 (https://a.co)\n"
        "1 failed, 5 passed in 9.00s\n"
    )
    assert dr.summarize_links(out) == (["1 failed, 5 passed", "Roles!C5: Page returned 404 (https://a.co)"], True)


def test_link_check_error_before_any_link_gives_the_reason():
    out = "ERROR tests/test_live.py - RuntimeError: Google sign-in is missing\n1 error in 0.50s\n"
    lines, bad = dr.summarize_links(out)
    assert bad is True and lines[-1] == "RuntimeError: Google sign-in is missing"


SYNC = """sync_email 2026-11-05T08:00:00 APPLY
== a@x.com
Contact C001: unchanged
  conflict, kept sheet value: {'field': 'title'}
  row 4: fill {'D': 'CEO'}
Touches: 2 to add, 4 already on the sheet
Touches row 9: DELETE held back, run by hand to apply (never happened)
Roles new: Acme / AE as Closed (declined)
== b@x.com: skipped (no new email)
== c@x.com
  FAILED: BadRequestError: nope
== d@x.com
Contact C004: unchanged
Touches: 3 to add, 0 already on the sheet
Written. 1 failed.
"""


def test_sync_totals_the_rows_and_keeps_what_needs_your_attention():
    lines, bad = dr.summarize_sync(SYNC)
    assert bad is True
    assert lines == [
        "c@x.com: BadRequestError: nope",
        "2 contacts with new mail, 5 Touches rows added",
        "a@x.com: conflict, kept sheet value: {'field': 'title'}",
        "Touches row 9: DELETE held back, run by hand to apply (never happened)",
        "Roles new: Acme / AE as Closed (declined)",
    ]


def test_sync_with_nothing_new():
    assert dr.summarize_sync("== a@x.com: skipped (no new email)\nWritten. 0 failed.\n") == (["No new mail"], False)


def test_sync_that_could_not_start_gives_the_reason():
    assert dr.summarize_sync("FAILED to start: RuntimeError: sign-in expired\n") == (["RuntimeError: sign-in expired"], True)


def test_linkedin_list_names_each_person():
    out = json.dumps([{"row": 35, "date": "2026-10-29", "company": "Initech", "person": "Ana Diaz"}])
    assert dr.summarize_linkedin(out) == (["1 to follow up", "Ana Diaz (Initech), request sent 2026-10-29"], False)


def test_linkedin_list_when_nobody_is_due():
    assert dr.summarize_linkedin("[]\n") == (["No follow-ups due"], False)


def lookups(results):
    return json.dumps(results, indent=2) + "\n" + json.dumps([], indent=2) + "\n"


def test_lookup_reports_each_person_and_flags_a_guessed_address():
    out = lookups([
        {"person": "Ana", "email": "ana@a.co", "email_type": "published"},
        {"person": "Bo", "email": "bo@b.co", "email_type": "pattern_guess"},
        {"person": "Cy", "email": "", "email_type": "not_found"},
    ])
    assert dr.summarize_lookup(out) == (["Ana: ana@a.co", "Bo: bo@b.co (guessed from the company's pattern)", "Cy: not found"], False)


def test_a_failed_lookup_fails_the_task_even_though_the_script_exits_0():
    assert dr.summarize_lookup(lookups([{"person": "Ana", "error": "timeout"}])) == (["Ana: lookup failed: timeout"], True)


def test_lookup_with_nobody_to_look_up():
    assert dr.summarize_lookup(lookups([])) == (["Nobody to look up"], False)


def test_classification_counts_the_cells_filled():
    assert dr.summarize_classification("Could not read https://a.co: boom\n{4: 'Other', 9: 'Other'}\n") == (["2 Counterpart Types filled"], False)
    assert dr.summarize_classification("{}\n") == (["Nothing to fill"], False)


# --- the email ---------------------------------------------------------------

OK = {"name": "Link check", "ok": True, "lines": ["6 passed"]}
BAD = {"name": "Email sync", "ok": False, "lines": ["a@x.com: boom"]}


def test_subject_says_when_everything_succeeded():
    assert dr.build_report([OK, OK], "Thursday, 5 November")[0] == "Job search: all 2 tasks succeeded"


def test_subject_counts_the_failures():
    assert dr.build_report([OK, BAD], "Thursday, 5 November")[0] == "Job search: 1 of 2 tasks failed"


def test_failures_come_first_with_their_reason():
    body = dr.build_report([OK, BAD], "Thursday, 5 November")[1]
    assert body.index("\u2717 EMAIL SYNC") < body.index("a@x.com: boom") < body.index("\u2713 LINK CHECK: 6 passed")


def test_a_long_task_is_cut_so_the_email_stays_one_page():
    result = {"name": "Other", "ok": False, "lines": [f"line {n}" for n in range(30)]}
    body = dr.build_report([result], "Thursday, 5 November")[1]
    assert "line 7" in body and "line 8" not in body and "and 22 more" in body


def test_a_runaway_line_is_shortened():
    result = {"name": "Other", "ok": True, "lines": ["x" * 900, "y"]}
    body = dr.build_report([result], "Thursday, 5 November")[1]
    assert max(len(line) for line in body.splitlines()) <= dr.MAX_LINE_CHARS + 4


def test_a_reason_is_not_cut_at_the_old_limit():
    reason = "r" * 300
    result = {"name": "Email sync", "ok": True, "lines": [f"Roles new: Acme / AE as Closed ({reason})"]}
    assert reason in dr.build_report([result], "Thursday, 5 November")[1]


def test_link_failures_show_company_and_role_with_a_plain_reason_and_the_row():
    result = {"name": "Link check", "ok": False, "lines": [
        "3 failed, 33 passed",
        "Roles!C15: Hooli / Deployed Engineer, Professional Services: Check failed: HTTP 404",
        "Roles!C20: Acme / AE: Check failed: HTTP 500",
        'Roles!C35: Umbrella / Not found - Umbrella: Dead posting: page titled "Not found - Umbrella"',
    ]}
    body = dr.build_report([result], "Monday, 9 November")[1]
    assert "\u2717 LINK CHECK: 3 failed, 33 passed" in body
    assert "  Hooli / Deployed Engineer, Professional Services\n    404, posting gone (row 15)" in body
    assert "  Acme / AE\n    HTTP 500 (row 20)" in body
    assert 'Dead posting: page titled "Not found - Umbrella" (row 35)' in body
    assert "Roles!C" not in body


def test_sync_roles_get_a_heading_and_the_reason_on_its_own_line():
    result = {"name": "Email sync", "ok": True, "lines": [
        "4 contacts with new mail, 28 Touches rows added",
        "Roles new: Stark Labs / Deployed Strategist as Contacted (Pat introduced Sam to Lee.)",
        "Roles row 29 Wayne Co / Founding Product Engineer: Not contacted -> Contacted (Dana introduced a role.)",
    ]}
    body = dr.build_report([result], "Monday, 9 November")[1]
    assert "\u2713 EMAIL SYNC: 4 contacts with new mail, 28 Touches rows added" in body
    assert "  Stark Labs / Deployed Strategist\n    New role, Contacted\n    Pat introduced Sam to Lee." in body
    assert "  Wayne Co / Founding Product Engineer\n    Not contacted \u2192 Contacted\n    Dana introduced a role." in body


def test_followups_and_conflicts_are_listed_first_under_needs_you():
    sync = {"name": "Email sync", "ok": True, "lines": [
        "1 contact with new mail, 2 Touches rows added",
        "m@p.ai: conflict, kept sheet value: {'field': 'title', 'sheet': 'Recruiter', 'new': 'Head of Talent'}",
    ]}
    li = {"name": "LinkedIn follow-up", "ok": True, "lines": ["1 to follow up", "Ana Diaz (Initech), request sent 2026-10-29"]}
    body = dr.build_report([OK, sync, li], "Monday, 9 November")[1]
    needs = body[body.index("NEEDS YOU"):body.index("\u2713 LINK CHECK")]
    assert "Follow up on LinkedIn: Ana Diaz (Initech), request sent 2026-10-29" in needs
    assert "Contact conflict: m@p.ai title. Sheet says Recruiter, email says Head of Talent. Kept Recruiter." in needs
    assert "conflict, kept" not in body[body.index("\u2713 EMAIL SYNC"):]
    assert "\u2713 LINKEDIN FOLLOW-UP: 1 to follow up (listed above)" in body


def test_no_needs_you_block_when_nothing_needs_the_reader():
    assert "NEEDS YOU" not in dr.build_report([OK], "Monday, 9 November")[1]


ARCHIVE = json.dumps({
    "applied": True,
    "moved": [{"company": "Acme", "role": "AE", "from": 15, "to": 40}],
    "renumbered": {"15": 40, "20": 19},
})


def test_closed_rows_summary_names_each_move_and_keeps_the_new_row_numbers():
    assert dr.summarize_archive(ARCHIVE) == (
        ["1 closed row moved to the bottom", "Acme / AE: row 15 \u2192 40"], False, {"renumbered": {15: 40, 20: 19}},
    )


def test_closed_rows_summary_when_nothing_moved():
    out = json.dumps({"applied": True, "moved": [], "renumbered": {}})
    assert dr.summarize_archive(out)[0] == ["No closed rows to move"]


def test_a_task_can_hand_extra_data_to_the_report():
    result = dr.run_step(step("print('x')", lambda out: (["done"], False, {"renumbered": {2: 3}})))
    assert result["renumbered"] == {2: 3}


def test_closed_rows_are_archived_after_the_tasks_that_close_them():
    names = [s.name for s in dr.STEPS]
    assert names.index("Link check") < names.index("Email sync") < names.index("Closed rows")
    assert "--apply" in dr.STEPS[names.index("Closed rows")].args


def test_link_failures_show_the_row_number_after_the_move():
    links = {"name": "Link check", "ok": False, "lines": [
        "2 failed",
        "Roles!C15: Acme / AE: Check failed: HTTP 404",
        "Roles!C20: Beta / SE: Check failed: HTTP 500",
    ]}
    archive = {"name": "Closed rows", "ok": True, "lines": ["1 closed row moved to the bottom", "Acme / AE: row 15 \u2192 40"],
               "renumbered": {15: 40, 20: 19}}
    body = dr.build_report([links, archive], "Monday, 30 November")[1]
    assert "404, posting gone (row 40)" in body and "HTTP 500 (row 19)" in body
    assert "\u2713 CLOSED ROWS: 1 closed row moved to the bottom" in body
    assert "Acme / AE: row 15 \u2192 40" in body
    assert links["lines"][1].startswith("Roles!C15")  # the caller's results are left alone


def fake_mail():
    sent = {}

    class Messages:
        def send(self, inbox_id, **kw):
            sent.update(inbox_id=inbox_id, **kw)

    class Inboxes:
        messages = Messages()

        def create(self, request):
            sent["client_id"] = request.client_id
            return SimpleNamespace(inbox_id="report@agentmail.to")

    return SimpleNamespace(inboxes=Inboxes()), sent


def test_report_goes_to_the_address_from_a_reused_inbox(monkeypatch):
    monkeypatch.setenv("REPORT_TO", "you@example.test")
    client, sent = fake_mail()
    dr.send_report("Subject", "Body", client)
    assert sent == {
        "client_id": "job-search-daily-report", "inbox_id": "report@agentmail.to",
        "to": "you@example.test", "subject": "Subject", "text": "Body",
    }


def test_no_report_address_sends_nothing(monkeypatch):
    monkeypatch.delenv("REPORT_TO", raising=False)
    client, sent = fake_mail()
    with pytest.raises(RuntimeError, match="REPORT_TO"):
        dr.send_report("Subject", "Body", client)
    assert sent == {}


def test_main_sends_one_report_covering_every_task(monkeypatch):
    monkeypatch.setattr(dr, "STEPS", [step("print('a')"), step("raise SystemExit(1)")])
    sent = []
    monkeypatch.setattr(dr, "send_report", lambda subject, body: sent.append(subject))
    assert dr.main() == 0
    assert sent == ["Job search: 1 of 2 tasks failed"]


def test_a_failed_send_exits_1_with_one_line_on_stderr(monkeypatch, capsys):
    monkeypatch.setattr(dr, "STEPS", [step("print('a')")])

    def boom(subject, body):
        raise ConnectionError("no\nnetwork")

    monkeypatch.setattr(dr, "send_report", boom)
    assert dr.main() == 1
    err = capsys.readouterr().err
    assert "no network" in err and len(err.strip().splitlines()) == 1


def test_the_reason_survives_a_long_test_name(tmp_path):
    """pytest drops ' - reason' when the line is wider than the terminal; the runner must prevent that."""
    test_file = tmp_path / "test_long.py"
    test_file.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('cell', ['Roles!C15'])\n"
        "def test_listing_is_live_and_title_matches_with_a_very_long_name_to_overflow_eighty_columns(cell):\n"
        "    assert False, 'Acme / Engineer: Check failed: HTTP 404'\n"
    )
    pytest_step = dr.Step("Link check", [sys.executable, "-m", "pytest", str(test_file), "-q", "-rfE", "--tb=no"], 1, dr.summarize_links)
    result = dr.run_step(pytest_step)
    assert result["ok"] is False
    assert "Roles!C15: Acme / Engineer: Check failed: HTTP 404" in result["lines"]
