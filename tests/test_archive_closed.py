import json

import archive_closed as ac


def role(company, status="Not contacted"):
    return ["2026-11-01", company, "AE", "", status]


def apply(rows, requests):
    """Replay the requests the way the Sheets API does, in order. Returns [(company, struck)] from row 2 down."""
    grid = [{"company": "header", "struck": False}] + [{"company": r[1] if len(r) > 1 else "", "struck": False} for r in rows]
    for request in requests:
        if "repeatCell" in request:
            cells = request["repeatCell"]["range"]
            for row in grid[cells["startRowIndex"]:cells["endRowIndex"]]:
                row["struck"] = request["repeatCell"]["cell"]["userEnteredFormat"]["textFormat"]["strikethrough"]
        else:
            move = request["moveDimension"]
            start, end = move["source"]["startIndex"], move["source"]["endIndex"]
            to = move["destinationIndex"]
            moved = grid[start:end]
            del grid[start:end]
            if to > start:
                to -= end - start
            grid[to:to] = moved
    return [(row["company"], row["struck"]) for row in grid[1:]]


def test_closed_rows_are_struck_and_moved_below_the_last_non_empty_row_in_order():
    rows = [role("A", "Closed"), role("B"), role("C", " closed "), role("D", "Contacted")]
    plan = ac.plan(rows)
    assert apply(rows, ac.requests(plan, 7)) == [("B", False), ("D", False), ("A", True), ("C", True)]


def test_rows_already_at_the_bottom_are_struck_but_not_moved():
    rows = [role("A"), role("B", "Closed"), role("C", "Closed")]
    plan = ac.plan(rows)
    assert plan["moved"] == []
    assert apply(rows, ac.requests(plan, 7)) == [("A", False), ("B", True), ("C", True)]


def test_a_newly_closed_row_goes_below_the_ones_already_at_the_bottom():
    rows = [role("A", "Closed"), role("B"), role("Old", "Closed")]
    assert [c for c, _ in apply(rows, ac.requests(ac.plan(rows), 7))] == ["B", "Old", "A"]


def test_a_blank_row_inside_the_bottom_block_does_not_cause_a_move():
    rows = [role("A"), role("B", "Closed"), [], role("C", "Closed")]
    assert ac.plan(rows)["moved"] == []


def test_any_filled_cell_counts_as_non_empty():
    rows = [role("A", "Closed"), role("B"), [], ["", "", "", "", "", "a note"], ["", " "]]
    assert [c for c, _ in apply(rows, ac.requests(ac.plan(rows), 7))] == ["B", "", "", "A", " "]


def test_plan_names_each_moved_row_and_every_row_that_changed_number():
    plan = ac.plan([role("A", "Closed"), role("B"), role("C")])
    assert plan["moved"] == [{"company": "A", "role": "AE", "from": 2, "to": 4}]
    assert plan["renumbered"] == {2: 4, 3: 2, 4: 3}


def test_nothing_closed_means_no_requests():
    assert ac.requests(ac.plan([role("A")]), 7) == []
    assert ac.requests(ac.plan([]), 7) == []


def test_only_strikethrough_formatting_is_changed():
    request = ac.requests(ac.plan([role("A", "Closed")]), 7)[0]["repeatCell"]
    assert request["fields"] == "userEnteredFormat.textFormat.strikethrough"
    assert request["range"]["sheetId"] == 7


def fake_sheet(monkeypatch, rows):
    sent = []

    class Service:
        def spreadsheets(self):
            return self

        def batchUpdate(self, **kw):
            sent.append(kw["body"]["requests"])
            return self

        def execute(self):
            return {}

    monkeypatch.setenv("SPREADSHEET_ID", "id")
    monkeypatch.setattr(ac.tools, "read_sheet", lambda rng: json.dumps(rows))
    monkeypatch.setattr(ac.tools, "_sheets_service", Service)
    monkeypatch.setattr(ac.tools, "_sheet_id", lambda sheet: 7)
    return sent


def test_a_dry_run_writes_nothing(monkeypatch, capsys):
    sent = fake_sheet(monkeypatch, [role("A", "Closed"), role("B")])
    ac.main([])
    assert sent == []
    assert json.loads(capsys.readouterr().out)["applied"] is False


def test_apply_sends_everything_in_one_request(monkeypatch, capsys):
    sent = fake_sheet(monkeypatch, [role("A", "Closed"), role("B")])
    ac.main(["--apply"])
    assert len(sent) == 1 and len(sent[0]) == 2
    assert json.loads(capsys.readouterr().out)["applied"] is True
