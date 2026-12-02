from datetime import date

import connections

TODAY = date(2026, 11, 4)


def row(d, company, person, channel, entry="Message Sent"):
    return [d, "C001", person, company, channel, entry]


def test_old_request_with_no_dm_is_unaccepted():
    rows = [row("2026-10-30", "Acme", "Ann", "LinkedIn connection")]
    assert connections.unaccepted(rows, TODAY) == [
        {"row": 2, "date": "2026-10-30", "company": "Acme", "person": "Ann"}
    ]


def test_waiting_period_is_three_days():
    assert connections.unaccepted([row("2026-11-01", "Acme", "Ann", "LinkedIn connection")], TODAY)
    assert not connections.unaccepted([row("2026-11-02", "Acme", "Ann", "LinkedIn connection")], TODAY)


def test_later_dm_means_accepted():
    rows = [
        row("2026-10-12", "Acme", "Ann", "LinkedIn connection"),
        row("2026-10-16", "Acme", "Ann", "LinkedIn DM"),
    ]
    assert connections.unaccepted(rows, TODAY) == []


def test_dm_on_the_same_day_counts_as_accepted():
    rows = [
        row("2026-10-12", "Acme", "Ann", "LinkedIn connection"),
        row("2026-10-12", "Acme", "Ann", "LinkedIn DM"),
    ]
    assert connections.unaccepted(rows, TODAY) == []


def test_inmail_does_not_count_as_acceptance():
    rows = [
        row("2026-10-12", "Acme", "Ann", "LinkedIn connection"),
        row("2026-10-16", "Acme", "Ann", "LinkedIn InMail"),
    ]
    assert len(connections.unaccepted(rows, TODAY)) == 1


def test_dm_before_the_request_does_not_count():
    rows = [
        row("2026-10-01", "Acme", "Ann", "LinkedIn DM"),
        row("2026-10-12", "Acme", "Ann", "LinkedIn connection"),
    ]
    assert len(connections.unaccepted(rows, TODAY)) == 1


def test_received_requests_are_ignored():
    rows = [row("2026-10-12", "Acme", "Ann", "LinkedIn connection", "Message Received")]
    assert connections.unaccepted(rows, TODAY) == []


def test_matching_is_case_insensitive_and_per_person():
    rows = [
        row("2026-10-12", "Acme", "Ann", "linkedin Connection"),
        row("2026-10-16", "ACME", " ann ", "LinkedIn DM"),
        row("2026-10-12", "Acme", "Bob", "LinkedIn connection"),
        row("2026-10-16", "Other", "Bob", "LinkedIn DM"),
    ]
    assert [r["person"] for r in connections.unaccepted(rows, TODAY)] == ["Bob"]


def test_short_and_blank_rows_are_skipped():
    assert connections.unaccepted([[], ["2026-10-12"], row("", "A", "B", "LinkedIn connection")], TODAY) == []


def test_closed_contact_is_skipped():
    rows = [row("2026-10-12", "Acme", "Ann", "LinkedIn connection")]
    assert connections.unaccepted(rows, TODAY, closed=frozenset({"c001"})) == []
    assert connections.unaccepted(rows, TODAY, closed=frozenset({"c002"}))


def test_closed_contacts_reads_status_column_by_header():
    rows = [
        ["Contact ID", "Person", "Status"],
        ["C001", "Ann", "Closed"],
        ["C002", "Bob", "Contacted"],
        ["C003", "Cy", " closed "],
        ["C004"],
    ]
    assert connections.closed_contacts(rows) == {"c001", "c003"}


def test_no_status_column_means_nobody_closed():
    assert connections.closed_contacts([["Contact ID", "Person"], ["C001", "Ann"]]) == frozenset()
    assert connections.closed_contacts([]) == frozenset()
