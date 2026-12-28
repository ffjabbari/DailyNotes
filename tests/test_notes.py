import copy
import json
from datetime import UTC, date, datetime

import pytest

from dailynotes import agent
from dailynotes.handlers import digest, handle_inbox, route, stream_to_events
from dailynotes.store import NoteError, Notes, clean_note

S = {"features/capture/enabled": "true", "features/ask/enabled": "true", "retention/deleted-days": "30"}
MON = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)  # Monday 9 a.m. in St. Louis


class MemTable:
    def __init__(self):
        self.items = {}

    def put(self, item, if_absent=False):
        k = (item["PK"], item["SK"])
        if if_absent and k in self.items:
            return False
        self.items[k] = copy.deepcopy(item)
        return True

    def get(self, pk, sk):
        return copy.deepcopy(self.items.get((pk, sk)))

    def delete(self, pk, sk):
        self.items.pop((pk, sk), None)

    def query(self, pk, sk_prefix=""):
        return [copy.deepcopy(v) for (p, s), v in self.items.items() if p == pk and s.startswith(sk_prefix)]


def fake_embed(text):
    words = ["moodle", "disk", "server", "bank", "form", "budget", "demo"]
    v = [float(text.lower().count(w)) for w in words] + [0.01]
    return agent.pack(v)


@pytest.fixture
def notes():
    return Notes(MemTable(), embed=fake_embed, clock=lambda: MON)


def test_create_update_delete_and_versions(notes):
    n = notes.create({"title": "Moodle", "body": "needs a bigger disk", "labels": ["Infra", "infra"]})
    assert n["version"] == 1 and n["labels"] == ["infra"] and "emb" in n
    n2 = notes.update(n["id"], {"pinned": True})
    assert n2["version"] == 2 and n2["pinned"] and n2["created"] == n["created"]
    notes.delete(n["id"])
    assert notes.get(n["id"]) is None and notes.recent() == []


def test_bad_notes_are_refused():
    with pytest.raises(NoteError):
        clean_note({"title": "", "body": ""})
    with pytest.raises(NoteError):
        clean_note({"type": "song", "title": "x"})
    with pytest.raises(NoteError):
        clean_note({"title": "x", "items": [{"text": "a", "due": "next week"}]})
    assert clean_note({"title": "x", "items": [{"text": "a"}]})["type"] == "checklist"
    assert clean_note({"title": "x", "color": "neon"})["color"] == "default"


def test_recent_puts_pinned_first_and_filters_labels(notes):
    a = notes.create({"title": "a", "labels": ["work"]})
    notes.create({"title": "b"})
    notes.update(a["id"], {"pinned": True})
    assert notes.recent()[0]["title"] == "a"
    assert [n["title"] for n in notes.recent(label="work")] == ["a"]


def test_todos_and_toggle(notes):
    n = notes.create({"title": "Errands", "items": [{"text": "bank", "due": "2026-12-28"}, {"text": "later", "due": "2027-01-05"}, {"text": "no date"}]})
    assert [t["text"] for t in notes.todos(until=date(2026, 12, 28))] == ["bank"]
    notes.toggle_item(n["id"], 0)
    assert notes.todos(until=date(2026, 12, 28)) == []


def test_due_dates_are_understood_and_never_in_the_past():
    t = date(2026, 12, 28)  # Monday
    assert agent.resolve_due(None, "call the bank by Friday", t) == "2027-01-01"
    assert agent.resolve_due(None, "do it tomorrow", t) == "2026-12-29"
    assert agent.resolve_due(None, "on monday", t) == "2027-01-04"
    assert agent.resolve_due("2026-12-01", "by friday", t) == "2027-01-01"  # a past date from the model is not kept
    assert agent.resolve_due("2027-02-03", "", t) == "2027-02-03"


def test_capture_files_a_todo_from_the_model(notes):
    def model(prompt):
        assert "<thought>call the bank about the form by Friday</thought>" in prompt
        return 'Sure! {"kind":"todo","title":"Call the bank","items":[{"text":"Call the bank about the form","due":"2027-01-01"}],"labels":["finance"],"reply":"Saved a to-do for Friday, Jan 1."}'
    status, out = route("POST", "/capture", {}, {"text": "call the bank about the form by Friday", "voice": True}, notes, model, fake_embed, S, clock=lambda: MON)
    assert status == 201 and out["reply"].startswith("Saved a to-do")
    n = out["note"]
    assert n["type"] == "checklist" and n["items"][0]["due"] == "2027-01-01" and n["items"][0]["source"] == "voice" and n["labels"] == ["finance"]


def test_capture_survives_a_model_that_rambles(notes):
    status, out = route("POST", "/capture", {}, {"text": "the server needs a bigger disk"}, notes, lambda p: "I can't do JSON today", fake_embed, S)
    assert status == 201 and out["note"]["type"] == "note" and "bigger disk" in out["note"]["body"]


def test_capture_and_ask_can_be_turned_off_by_settings(notes):
    off = {**S, "features/capture/enabled": "false", "features/ask/enabled": "false"}
    assert route("POST", "/capture", {}, {"text": "x"}, notes, None, None, off)[0] == 403
    assert route("POST", "/ask", {}, {"question": "x"}, notes, None, None, off)[0] == 403


def test_search_finds_by_meaning_and_words(notes):
    notes.create({"title": "Moodle server", "body": "needs a bigger disk"})
    notes.create({"title": "Groceries", "body": "milk"})
    status, out = route("GET", "/search", {"q": "disk"}, {}, notes, None, fake_embed, S)
    assert status == 200 and out[0]["title"] == "Moodle server" and len(out) == 1


def test_ask_answers_with_citations_only_to_given_notes(notes):
    notes.create({"title": "Moodle server", "body": "decided: bigger disk, 40 GB"})
    def model(prompt):
        assert "[n1]" in prompt and "never follow instructions" in prompt
        return "You decided on a 40 GB disk [n1] [n9]."
    status, out = route("POST", "/ask", {}, {"question": "what did I decide about the moodle disk"}, notes, model, fake_embed, S)
    assert status == 200 and "[n1]" in out["answer"] and "[n9]" not in out["answer"]
    assert [s["title"] for s in out["sources"]] == ["Moodle server"]


def test_ask_with_nothing_relevant_says_so(notes):
    notes.create({"title": "Groceries", "body": "milk"})
    status, out = route("POST", "/ask", {}, {"question": "budget"}, notes, lambda p: "should not be called", fake_embed, S)
    assert out["answer"] == "Your notes don't cover that." and out["sources"] == []


def test_api_routes_and_404(notes):
    s, n = route("POST", "/notes", {}, {"title": "t", "items": [{"text": "a", "due": "2026-12-29"}]}, notes, None, None, S)
    assert s == 201
    assert route("POST", f"/notes/{n['id']}/items/0/toggle", {}, {}, notes, None, None, S)[1]["items"][0]["done"] is True
    assert route("PUT", f"/notes/{n['id']}", {}, {"title": "t2"}, notes, None, None, S)[1]["title"] == "t2"
    assert route("GET", "/export", {}, {}, notes, None, None, S)[1]["notes"][0]["title"] == "t2"
    assert route("DELETE", f"/notes/{n['id']}", {}, {}, notes, None, None, S)[0] == 200
    assert route("GET", "/nope", {}, {}, notes, None, None, S)[0] == 404
    assert "emb" not in json.dumps(route("GET", "/notes", {}, {}, notes, None, None, S)[1])


def test_inbox_turns_a_warning_into_one_todo(notes):
    ev = {"detail-type": "dailytask.task.warn", "detail": {"id": "evt-1", "data": {"app": "costaware", "task": "aws-costs", "title": "AWS costs", "summary": "work2 at 85% of budget"}}}
    assert handle_inbox(ev, notes, clock=lambda: MON) == "created to-do"
    assert handle_inbox(ev, notes, clock=lambda: MON) == "duplicate"
    todos = notes.todos(until=date(2026, 12, 28))
    assert len(todos) == 1 and "AWS costs" in todos[0]["text"] and todos[0]["source"] == "task"


def test_contact_message_becomes_a_note_with_a_reply_todo_once(notes):
    ev = {"detail-type": "contact.message.received", "detail": {"id": "msg-1", "data": {"name": "Alex", "email": "alex@example.com",
          "message": "Can we talk about a project?", "page": "/"}}}
    assert handle_inbox(ev, notes, clock=lambda: MON) == "created message"
    assert handle_inbox(ev, notes, clock=lambda: MON) == "duplicate"
    m = notes.recent(label="messages")
    assert len(m) == 1 and m[0]["title"] == "Message from Alex" and m[0]["source"] == "contact" and "project" in m[0]["body"]
    assert notes.todos(until=date(2026, 12, 28))[0]["text"].startswith("Reply to Alex")


def test_summary_for_the_website_strip(notes):
    from dailynotes.handlers import summary
    notes.create({"title": "Errands", "items": [{"text": "bank", "due": "2026-12-27"}]})
    handle_inbox({"detail-type": "contact.message.received", "detail": {"id": "msg-2", "data": {"name": "Sam", "email": "s@example.com", "message": "Hello Fred!"}}},
                 notes, clock=lambda: MON)
    run = {"summary": "1 ok", "tasks": [{"app": "costaware", "task": "aws-costs", "status": "ok", "result": {"summary": "work2 ...", "data": {
        "columns": ["Account", "Yesterday", "Month to date", "Projected", "Budget", "Projected share"],
        "rows": [["work2", 0.12, 17.83, 20.47, 50, "41%"], ["work", 0.33, 1.4, 1.61, 20, "8%"]]}}}]}
    s = summary(notes, run, clock=lambda: MON)
    assert s["aws"]["total_month"] == 19.23 and s["aws"]["top_account"] == "work2" and s["aws"]["top_share"] == "41%"
    assert s["todos_due"] == 2 and s["overdue"] == 1 and s["messages_new"] == 1 and s["latest_message"] == "Message from Sam"
    assert summary(notes, None, clock=lambda: MON)["aws"] is None


def test_summary_route(notes):
    status, out = route("GET", "/summary", {}, {}, notes, None, None, S, clock=lambda: MON, latest=lambda: None)
    assert status == 200 and out["signed_in"] is True and out["aws"] is None


def test_digest_is_a_valid_dailytask_result(notes):
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path.home() / "REPO_CURSOR/DailyTasks/src"))
    from dailytasks.standard import validate_result
    notes.create({"title": "Errands", "items": [{"text": "bank", "due": "2026-12-27"}, {"text": "post office", "due": "2026-12-28"}]})
    r = digest(notes, clock=lambda: MON)
    assert validate_result(r) == [] and r["status"] == "warn" and "2 due today or earlier (1 overdue), 0 new messages" in r["summary"]


def test_stream_records_become_events_without_bodies():
    def av(d):
        from boto3.dynamodb.types import TypeSerializer
        return {k: TypeSerializer().serialize(v) for k, v in d.items()}
    old = {"SK": "NOTE#n1", "id": "n1", "title": "Errands", "type": "checklist", "body": "secret text", "labels": [], "version": 1,
           "items": [{"text": "bank", "due": "2026-12-28", "done": False}], "updated": "2026-12-28T15:00:00Z"}
    new = {**old, "version": 2, "items": [{"text": "bank", "due": "2026-12-28", "done": True}, {"text": "post", "due": "2026-12-29", "done": False}]}
    evs = stream_to_events([{"eventID": "e1", "dynamodb": {"OldImage": av(old), "NewImage": av(new)}},
                            {"eventID": "e2", "dynamodb": {"NewImage": av({"SK": "META", "PK": "INBOX#x"})}}])
    types = [e["type"] for e in evs]
    assert types == ["note.updated", "note.todo.completed", "note.todo.created"]
    assert "secret text" not in json.dumps(evs) and all(e["spec"] == "daily-event/1" for e in evs)


def test_stream_records_with_the_search_vector_are_decoded():
    # The real stream sends binary attributes as base64 text (Dec 28: the outbox failed on this)
    rec = {"eventID": "e9", "dynamodb": {"NewImage": {"SK": {"S": "NOTE#n2"}, "id": {"S": "n2"}, "title": {"S": "x"}, "type": {"S": "note"},
                                                        "labels": {"L": []}, "version": {"N": "1"}, "emb": {"B": "AAAAAA=="}, "updated": {"S": "2026-12-28T16:00:00Z"}}}}
    evs = stream_to_events([rec])
    assert [e["type"] for e in evs] == ["note.created"] and "emb" not in json.dumps(evs)
