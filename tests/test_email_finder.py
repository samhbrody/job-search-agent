from types import SimpleNamespace

import pytest

import email_finder


class FakeClient:
    def __init__(self, content):
        self.content = content
        self.created = None
        self.task_run = SimpleNamespace(create=self._create, result=self._result)

    def _create(self, **kwargs):
        self.created = kwargs
        return SimpleNamespace(run_id="run_1")

    def _result(self, run_id, api_timeout):
        assert run_id == "run_1"
        return SimpleNamespace(output=SimpleNamespace(type="json", content=self.content))


GOOD = {"email": "ann@acme.com", "email_type": "published", "source_url": "https://acme.com/team", "confidence": "high"}


def test_sends_only_person_and_company():
    client = FakeClient(GOOD)
    email_finder.find_email("Ann Lee", "Acme", client=client)
    assert client.created["input"] == {"person": "Ann Lee", "company": "Acme"}
    assert client.created["processor"] == "base"


def test_returns_exactly_the_four_fields():
    client = FakeClient({**GOOD, "extra": "x"})
    assert email_finder.find_email("Ann Lee", "Acme", client=client) == GOOD


def test_schema_requires_the_four_fields():
    schema = email_finder.OUTPUT_SCHEMA["json_schema"]
    assert set(schema["required"]) == {"email", "email_type", "source_url", "confidence"}
    assert schema["additionalProperties"] is False


def test_missing_field_or_bad_value_raises():
    with pytest.raises(ValueError):
        email_finder.find_email("A", "B", client=FakeClient({"email": "x@y.com"}))
    with pytest.raises(ValueError):
        email_finder.find_email("A", "B", client=FakeClient({**GOOD, "confidence": "great"}))


def test_missing_api_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    monkeypatch.setattr(email_finder, "load_dotenv", lambda: None)
    with pytest.raises(RuntimeError, match="PARALLEL_API_KEY"):
        email_finder.find_email("A", "B")
