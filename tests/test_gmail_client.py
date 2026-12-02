import base64
from unittest.mock import MagicMock

import pytest

import gmail_client
import sync_email


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def msg(id, frm, date, text, to="sam@x.test", parts=None):
    payload = {
        "headers": [
            {"name": "From", "value": frm}, {"name": "To", "value": to},
            {"name": "Date", "value": date}, {"name": "Subject", "value": "Hi"},
        ],
        "mimeType": "text/plain", "body": {"data": b64(text)},
    }
    if parts:
        payload = {**payload, "mimeType": "multipart/mixed", "body": {}, "parts": parts}
    return {"id": id, "payload": payload}


def fake_service(threads_get=None, listing=None):
    svc = MagicMock()
    users = svc.users.return_value
    users.getProfile.return_value.execute.return_value = {"emailAddress": "Sam@x.test"}
    if threads_get:
        users.threads.return_value.get.return_value.execute.return_value = threads_get
    if listing:
        users.threads.return_value.list.return_value.execute.side_effect = listing
    return svc


def test_query_covers_from_to_cc_and_rejects_bad_input():
    assert gmail_client.build_query("a@b.co") == "from:a@b.co OR to:a@b.co OR cc:a@b.co"
    with pytest.raises(ValueError):
        gmail_client.build_query("a@b.co OR in:anywhere")


def test_search_follows_pages_and_respects_max():
    svc = fake_service(listing=[
        {"threads": [{"id": "1", "snippet": "a"}, {"id": "2"}], "nextPageToken": "p2"},
        {"threads": [{"id": "3"}]},
    ])
    out = gmail_client.search_threads("a@b.co", max_results=3, service=svc)
    assert [t["id"] for t in out] == ["1", "2", "3"]


def test_search_with_no_results():
    svc = fake_service(listing=[{}])
    assert gmail_client.search_threads("a@b.co", service=svc) == []


def test_thread_orders_marks_direction_and_strips_quotes():
    thread = {"messages": [
        msg("2", "Dana <dana@t.co>", "Wed, 17 Sep 2026 10:00:00 +0000",
            "Sounds good\n\nOn Tue, Sam wrote:\n> hello"),
        msg("1", "Sam <sam@x.test>", "Tue, 16 Sep 2026 10:00:00 +0000", "hello"),
    ]}
    out = gmail_client.get_thread("t", service=fake_service(threads_get=thread))
    assert [m["id"] for m in out] == ["1", "2"]
    assert [m["direction"] for m in out] == ["sent", "received"]
    assert out[1]["body"] == "Sounds good"


def test_html_fallback_and_attachment_names():
    parts = [
        {"mimeType": "text/html", "body": {"data": b64("<p>Hi<br>there</p>")}},
        {"mimeType": "application/pdf", "filename": "resume.pdf", "body": {}},
    ]
    m = msg("1", "sam@x.test", "Tue, 16 Sep 2026 10:00:00 +0000", "", parts=parts)
    out = gmail_client.parse_message(m, "sam@x.test")
    assert out["body"] == "Hi\nthere"
    assert out["attachments"] == ["resume.pdf"]


def test_strip_markup_removes_link_targets_and_bold_asterisks():
    text = "partnering with *Soylent <https://example.test/job>* on a *Founding Account Manager* role\n- 3 * 4 = 12"
    assert gmail_client.strip_markup(text) == "partnering with Soylent on a Founding Account Manager role\n- 3 * 4 = 12"


def test_strip_markup_handles_bold_wrapped_over_two_lines():
    assert gmail_client.strip_markup("a *Founding Account\nManager* role") == "a Founding Account\nManager role"


def _without_date_header(message):
    message["payload"]["headers"] = [h for h in message["payload"]["headers"] if h["name"] != "Date"]
    return message


def test_missing_date_header_uses_gmails_own_timestamp():
    m = _without_date_header(msg("1", "a@b.co", "", "hi"))
    m["internalDate"] = "1790000000000"
    assert gmail_client.parse_message(m, "sam@x.test")["date"] == "2026-09-21T14:13:20+00:00"


def test_unreadable_date_header_uses_gmails_own_timestamp():
    m = msg("1", "a@b.co", "not a date", "hi")
    m["internalDate"] = "1790000000000"
    assert gmail_client.parse_message(m, "sam@x.test")["date"] == "2026-09-21T14:13:20+00:00"


def test_cc_header_is_kept():
    m = msg("1", "a@b.co", "Tue, 16 Sep 2026 10:00:00 +0000", "hi")
    m["payload"]["headers"].append({"name": "Cc", "value": "Dana <dana@t.co>"})
    assert gmail_client.parse_message(m, "sam@x.test")["cc"] == "Dana <dana@t.co>"


def test_html_body_leaves_out_style_script_and_title_text():
    markup = (
        "<html><head><title>Newsletter</title><style>.a { color: red }</style></head>"
        "<body><script>track();</script><p>Hello</p><style>.b { top: 0 }</style><p>Dana</p></body></html>"
    )
    m = msg("1", "a@b.co", "Tue, 16 Sep 2026 10:00:00 +0000", "", parts=[{"mimeType": "text/html", "body": {"data": b64(markup)}}])
    assert gmail_client.parse_message(m, "sam@x.test")["body"] == "Hello\nDana"


@pytest.fixture
def clear_service_cache():
    yield
    gmail_client._gmail_service.cache_clear()


def test_a_batch_shares_one_service_and_one_profile_lookup(monkeypatch, clear_service_cache):
    listing = [{"threads": [{"id": "1"}, {"id": "2"}]}, {"threads": [{"id": "3"}]}]
    svc = fake_service(threads_get={"messages": []}, listing=listing)
    built = []
    monkeypatch.setattr(gmail_client, "get_google_credentials", lambda: None)
    monkeypatch.setattr(gmail_client, "build", lambda *a, **k: built.append(a) or svc)
    sync_email.thread_messages("a@b.co")
    sync_email.thread_messages("c@d.co")
    assert len(built) == 1
    assert svc.users.return_value.getProfile.return_value.execute.call_count == 1
    assert svc.users.return_value.threads.return_value.get.return_value.execute.call_count == 3
