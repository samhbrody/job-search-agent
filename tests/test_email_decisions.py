import json
from datetime import date
from types import SimpleNamespace

import pytest

import email_decisions as ed

ROWS = [
    ["2026-11-05", "Wayne Co", "Developer Success Engineer", "Passed checks", "Contacted"],
    ["2026-11-02", "Vandelay", "No Roles", "No link to check", "Not contacted"],
    ["2026-11-03", "Initrode", "N/A", "No link to check", "Interview scheduled"],
    ["2026-11-04", "Pied Piper", "Solutions Architect", "Passed checks", "Not contacted"],
]
MSG = {"id": "1", "date": "2026-11-04T21:30:00+00:00", "from": "a@b.co", "to": "me", "subject": "Canceled",
       "direction": "received", "body": "Role is no longer available.", "attachments": []}


def fake_client(answer, stop_reason="end_turn"):
    calls = []

    class Messages:
        def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(stop_reason=stop_reason, content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=json.dumps(answer)),
            ])

    return SimpleNamespace(messages=Messages()), calls


def test_candidate_roles_skip_placeholders_and_number_rows_from_2():
    roles = ed.candidate_roles(ROWS)
    assert [(r["row"], r["company"]) for r in roles] == [(2, "Wayne Co"), (5, "Pied Piper")]


def test_decide_validates_the_answer():
    roles = ed.candidate_roles(ROWS)
    answer = {
        "counterpart_type": "Agency Recruiter", "title": " Recruiter ",
        "role_updates": [
            {"row": 2, "status": "Closed", "reason": "cancelled"},
            {"row": 5, "status": "Not contacted", "reason": "no-op"},   # same as current: dropped
            {"row": 99, "status": "Closed", "reason": "not offered"},   # unknown row: dropped
            {"row": 2, "status": "Bogus", "reason": "bad status"},      # dropped
        ],
        "new_roles": [
            {"company": "Soylent", "role": "Founding AM", "status": "Closed", "reason": "declined"},
            {"company": "pied piper", "role": "solutions architect", "status": "Contacted", "reason": "already listed"},
        ],
    }
    client, calls = fake_client(answer)
    out = ed.decide([MSG], {"person": "L", "email": "a@b.co"}, roles, date(2026, 11, 5), client)
    assert out["counterpart_type"] == "Agency Recruiter" and out["title"] == "Recruiter"
    assert [(u["row"], u["status"], u["was"]) for u in out["role_updates"]] == [(2, "Closed", "Contacted")]
    assert [n["company"] for n in out["new_roles"]] == ["Soylent"]
    prompt = calls[0]["messages"][0]["content"]
    assert "2: Wayne Co | Developer Success Engineer | Contacted" in prompt and "Role is no longer available." in prompt
    assert calls[0]["output_config"]["format"]["schema"]["properties"]["role_updates"]
    assert "tool_choice" not in calls[0]  # claude-sonnet-5-5 answers it with a 400


def _objects(schema):
    if schema.get("type") == "object":
        yield schema
    for child in schema.get("properties", {}).values():
        yield from _objects(child)
    if "items" in schema:
        yield from _objects(schema["items"])


def test_every_object_in_the_schema_closes_additional_properties():
    objects = list(_objects(ed.SCHEMA))
    assert len(objects) == 4
    assert all(o.get("additionalProperties") is False for o in objects)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_an_unfinished_answer_fails_the_contact_instead_of_being_read(stop_reason):
    client, _ = fake_client({"counterpart_type": "Other"}, stop_reason)
    with pytest.raises(RuntimeError, match=stop_reason):
        ed.decide([MSG], {"person": "L"}, [], date(2026, 11, 5), client)


def test_unknown_counterpart_type_becomes_blank():
    assert ed.validate({"counterpart_type": "Wizard"}, [])["counterpart_type"] == ""


def test_touch_fixes_are_limited_to_rows_that_were_offered():
    raw = {"touch_fixes": [
        {"row": 3, "action": "delete", "reason": "cancelled"},
        {"row": 50, "action": "delete", "reason": "never shown"},
        {"row": 3, "action": "explode", "reason": "bad action"},
    ]}
    out = ed.validate(raw, [], [{"row": 3}])
    assert [f["row"] for f in out["touch_fixes"]] == [3]


def test_prompt_lists_the_contacts_touch_rows():
    prompt = ed.build_prompt([MSG], {"person": "L"}, [], date(2026, 11, 5),
                             [{"row": 42, "date": "2026-11-05", "channel": "Video Call", "entry_type": "Interview", "subject": "", "message": ""}])
    assert "42: 2026-11-05 | Video Call | Interview" in prompt
