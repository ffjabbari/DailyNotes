"""DailyNotes 1b: Keep import, reminders, auto-labels and links, sending to Calendar and Documents (Docs/007 FR-N13 to FR-N16)."""
import json
from datetime import UTC, date, datetime
import pytest
from boto3.dynamodb.types import TypeSerializer
from dailynotes import keep, reminders
from dailynotes.handlers import fire, handle_inbox, pull, route, schedule_changes, send_note, stream_to_events
from dailynotes.store import NoteError, Notes, clean_note
from test_notes import MON, S, MemTable, fake_embed
@pytest.fixture
def notes():
    return Notes(MemTable(), embed=fake_embed, clock=lambda: MON)
KEEP = [
    {"title": "Groceries", "listContent": [{"text": "milk", "isChecked": False}, {"text": "eggs", "isChecked": True}], "color": "YELLOW",
     "labels": [{"name": "Home"}], "isPinned": True, "createdTimestampUsec": 1700000000000000},
    {"title": "", "textContent": "Moodle disk is at 80%", "color": "CERULEAN", "isArchived": True, "createdTimestampUsec": 1700000001000000},
    {"title": "old", "textContent": "gone", "isTrashed": True},
    {"title": "", "textContent": "", "attachments": [{"filePath": "x.png"}]},
]
def test_keep_export_imports_once_with_its_dates_labels_and_colors(notes):
    assert keep.import_batch(notes, KEEP) == {"imported": 2, "already": 0, "skipped": 2}
    assert keep.import_batch(notes, KEEP) == {"imported": 0, "already": 2, "skipped": 2}
    g = next(n for n in notes.all() if n["title"] == "Groceries")
    assert g["type"] == "checklist" and [i["done"] for i in g["items"]] == [False, True]
    assert g["labels"] == ["home", "keep"] and g["color"] == "yellow" and g["pinned"] and g["created"].startswith("2023-11-14")
    m = next(n for n in notes.all() if n["body"].startswith("Moodle"))
    assert m["archived"] and m["color"] == "blue" and m["source"] == "import" and m["link"].startswith("keep:")
def test_keep_import_refuses_big_or_bad_batches(notes):
    with pytest.raises(NoteError):
        keep.import_batch(notes, [{}] * 51)
    with pytest.raises(NoteError):
        keep.import_batch(notes, {"title": "x"})
def test_reminder_is_checked():
    assert clean_note({"title": "x", "remind": {"at": "2026-12-29T09:00", "repeat": "weekly"}})["remind"] == {"at": "2026-12-29T09:00", "repeat": "weekly"}
    assert clean_note({"title": "x", "remind": None})["remind"] is None
    for bad in ({"at": "tomorrow"}, {"at": "2026-12-29T09:00", "repeat": "hourly"}, "9am"):
        with pytest.raises(NoteError):
            clean_note({"title": "x", "remind": bad})
@pytest.mark.parametrize("repeat,expr", [("none", "at(2026-12-29T09:05:00)"), ("daily", "cron(5 9 * * ? *)"),
                                         ("weekly", "cron(5 9 ? * TUE *)"), ("monthly", "cron(5 9 29 * ? *)"), ("yearly", "cron(5 9 29 12 ? *)")])
def test_schedule_expressions(repeat, expr):
    assert reminders.expression({"at": "2026-12-29T09:05", "repeat": repeat}) == expr
class FakeScheduler:
    class exceptions:
        class ResourceNotFoundException(Exception):
            pass
    def __init__(self):
        self.s = {}
    def create_schedule(self, **a):
        self.s[a["Name"]] = a
    def update_schedule(self, **a):
        if a["Name"] not in self.s:
            raise self.exceptions.ResourceNotFoundException()
        self.s[a["Name"]] = a
    def delete_schedule(self, Name, GroupName):
        if Name not in self.s:
            raise self.exceptions.ResourceNotFoundException()
        del self.s[Name]
def test_schedules_follow_the_note():
    sch, r = FakeScheduler(), {"at": "2026-12-29T09:00", "repeat": "none"}
    assert reminders.sync("n1", r, sch, "dailynotes", "arn:fn", "arn:role") == "created"
    a = sch.s["note-n1"]
    assert a["ScheduleExpressionTimezone"] == "America/Chicago" and a["ActionAfterCompletion"] == "DELETE" and json.loads(a["Target"]["Input"]) == {"note_id": "n1"}
    assert reminders.sync("n1", {**r, "repeat": "daily"}, sch, "dailynotes", "arn:fn", "arn:role") == "updated"
    assert "ActionAfterCompletion" not in sch.s["note-n1"]
    assert reminders.sync("n1", None, sch, "dailynotes", "arn:fn", "arn:role") == "deleted"
    assert reminders.sync("n1", None, sch, "dailynotes", "arn:fn", "arn:role") == "none"
def rec(old, new, eid="e1"):
    ser = TypeSerializer()
    d = {"Keys": {"SK": {"S": (new or old)["SK"]}}}
    if old:
        d["OldImage"] = {k: ser.serialize(v) for k, v in old.items()}
    if new:
        d["NewImage"] = {k: ser.serialize(v) for k, v in new.items()}
    return {"eventID": eid, "dynamodb": d}
def test_outbox_knows_which_reminders_to_schedule():
    base = {"PK": "USER#fred", "SK": "NOTE#n1", "id": "n1", "title": "Call bank", "labels": [], "items": [], "updated": "2026-12-28T15:00:00Z"}
    later = {"at": "2026-12-29T09:00", "repeat": "none"}
    past = {"at": "2026-12-27T09:00", "repeat": "none"}
    assert schedule_changes([rec(None, base)], clock=lambda: MON) == {}  # no reminder before or after: no Scheduler call
    assert schedule_changes([rec(base, {**base, "remind": later})], clock=lambda: MON) == {"n1": later}
    assert schedule_changes([rec({**base, "remind": later}, {**base, "remind": later, "archived": True})], clock=lambda: MON) == {"n1": None}
    assert schedule_changes([rec(base, {**base, "remind": past})], clock=lambda: MON) == {"n1": None}
    weekly = {**past, "repeat": "weekly"}
    assert schedule_changes([rec(base, {**base, "remind": weekly})], clock=lambda: MON) == {"n1": weekly}
    assert schedule_changes([rec({**base, "remind": later}, {**base, "remind": later, "title": "x"})], clock=lambda: MON) == {}
def test_agenda_label_sends_iu04_once():
    base = {"PK": "USER#fred", "SK": "NOTE#n1", "id": "n1", "title": "Topics", "labels": [], "items": [], "updated": "t"}
    ev = stream_to_events([rec(base, {**base, "labels": ["agenda"]})])
    assert [e["type"] for e in ev] == ["note.updated", "note.agenda.item.added"]
    ev = stream_to_events([rec({**base, "labels": ["agenda"]}, {**base, "labels": ["agenda"], "title": "T2"})])
    assert [e["type"] for e in ev] == ["note.updated"]
def test_a_fired_reminder_is_queued_for_the_mac_once(notes):
    n = notes.create({"title": "Call bank", "items": [{"text": "ask about the form"}], "remind": {"at": "2026-12-29T09:00"}})
    plain = notes.create({"title": "no reminder"})
    assert fire(plain["id"], notes, clock=lambda: MON) is None
    msg = fire(n["id"], notes, clock=lambda: MON)
    assert msg["text"] == "ask about the form" and msg["url"].endswith(n["id"])
    got = pull(notes)
    assert [g["note_id"] for g in got] == [n["id"]] and pull(notes) == []
def test_suggest_labels_and_related_notes(notes):
    notes.create({"title": "Moodle server", "body": "disk at 80%", "labels": ["moodle"]})
    notes.create({"title": "Bank form", "body": "bank wants the form", "labels": ["bank"]})
    model = lambda p: '{"labels": ["Moodle", "moodle", "Ops!", "servers", "a-very-long-label-that-is-way-too-long-for-us"]}'
    code, out = route("POST", "/suggest", {}, {"title": "Moodle disk", "body": "server disk filling"}, notes, model, fake_embed, S)
    assert code == 200 and out["labels"] == ["moodle", "servers"]
    assert [r["title"] for r in out["related"]] == ["Moodle server"]
    code, out = route("POST", "/suggest", {}, {"title": "x"}, notes, lambda p: "no json", None, S)
    assert out == {"labels": [], "related": []}
def test_send_meeting_to_calendar_as_a_draft_and_note_to_documents(notes):
    n = notes.create({"title": "Bill", "body": "meet Bill Tuesday at 10 about the demo"})
    sent = []
    model = lambda p: '{"found": true, "title": "Demo with Bill", "date": "2026-12-29", "time": "10:00", "minutes": 9999, "people": ["Bill"]}'
    code, out = route("POST", f"/notes/{n['id']}/send", {}, {"to": "calendar"}, notes, model, None, S, clock=lambda: MON, emit=sent.extend)
    assert code == 200 and out["sent"] and out["draft"] == {"title": "Demo with Bill", "date": "2026-12-29", "time": "10:00", "minutes": 480, "people": ["Bill"]}
    assert sent[0]["type"] == "note.meeting.detected" and "body" not in json.dumps(sent[0]["data"])
    out = send_note(n, "calendar", lambda p: '{"found": false}', sent.extend, clock=lambda: MON)
    assert out["sent"] is False and len(sent) == 1
    out = send_note(n, "documents", None, sent.extend, clock=lambda: MON)
    assert out["sent"] and sent[-1]["type"] == "note.promote.requested" and sent[-1]["data"] == {"note_id": n["id"], "title": "Bill"}
    with pytest.raises(NoteError):
        send_note(n, "email", None, sent.extend)
def test_past_meeting_dates_are_not_sent(notes):
    n = notes.create({"title": "old", "body": "we met"})
    out = send_note(n, "calendar", lambda p: '{"found": true, "date": "2026-12-01"}', lambda e: None, clock=lambda: MON)
    assert out["sent"] is False
def test_1b_features_can_be_turned_off(notes):
    off = {**S, "features/import/enabled": "false", "features/autolabel/enabled": "false", "features/send/enabled": "false"}
    n = notes.create({"title": "x"})
    for path, body in (("/import", {"notes": []}), ("/suggest", {"title": "x"}), (f"/notes/{n['id']}/send", {"to": "documents"})):
        assert route("POST", path, {}, body, notes, None, None, off)[0] == 403
def test_website_messages_and_warnings_go_to_the_phone_unless_switched_off(notes):
    msg = {"detail-type": "contact.message.received", "detail": {"id": "m1", "data": {"name": "Ann", "email": "a@x.com", "message": "Can we talk?"}}}
    assert handle_inbox(msg, notes, clock=lambda: MON, s={}) == "created message"
    warn = {"detail-type": "dailytask.task.warn", "detail": {"id": "w1", "data": {"title": "AWS costs", "summary": "work2 at 85% of budget"}}}
    assert handle_inbox(warn, notes, clock=lambda: MON, s={}) == "created to-do"
    got = pull(notes)
    assert [g["headline"] for g in got] == ["Website message from Ann", "Daily task warning: AWS costs"]
    assert "Can we talk?" in got[0]["text"] and got[0]["url"].endswith("#messages")
    off = {"phone/messages": "false", "phone/warnings": "false"}
    handle_inbox({**msg, "detail": {**msg["detail"], "id": "m2"}}, notes, clock=lambda: MON, s=off)
    handle_inbox({**warn, "detail": {**warn["detail"], "id": "w2"}}, notes, clock=lambda: MON, s=off)
    assert pull(notes) == []
def test_phone_switches_and_test_message(notes):
    saved = {}
    code, out = route("GET", "/phone", {}, {}, notes, None, None, {**S, "phone/warnings": "false"})
    assert code == 200 and {k["kind"]: k["on"] for k in out} == {"reminders": True, "messages": True, "warnings": False, "briefings": True}
    route("PUT", "/phone", {}, {"kind": "messages", "on": False}, notes, None, None, S, put_setting=saved.__setitem__)
    assert saved == {"phone/messages": "false"}
    for bad in ({"kind": "everything", "on": True}, {"kind": "messages", "on": "yes"}):
        with pytest.raises(NoteError):
            route("PUT", "/phone", {}, bad, notes, None, None, S, put_setting=saved.__setitem__)
    assert route("POST", "/phone/test", {}, {}, notes, None, None, S, clock=lambda: MON)[1]["queued"]
    assert [g["kind"] for g in pull(notes)] == ["test"]
def test_reminder_respects_the_phone_switch(notes):
    n = notes.create({"title": "Call bank", "remind": {"at": "2026-12-29T09:00"}})
    assert fire(n["id"], notes, clock=lambda: MON, phone=False)["title"] == "Call bank"
    assert pull(notes) == []
def test_a_document_made_from_a_note_is_linked_back_once(notes):
    n = notes.create({"title": "Moodle demo", "body": "Alex on Jan 5"})
    ev = {"detail-type": "document.created", "detail": {"id": "d1", "data": {"note_id": n["id"], "title": "Moodle demo", "url": "https://docs.google.com/x"}}}
    assert handle_inbox(ev, notes, clock=lambda: MON, s={}) == "linked document"
    got = notes.get(n["id"])
    assert got["body"].endswith("Document: Moodle demo https://docs.google.com/x") and "document" in got["labels"]
    assert handle_inbox({**ev, "detail": {**ev["detail"], "id": "d2"}}, notes, clock=lambda: MON, s={}) == "linked document"
    assert notes.get(n["id"])["body"].count("Document:") == 1
    assert handle_inbox({**ev, "detail": {"id": "d3", "data": {"note_id": n["id"], "url": "javascript:x"}}}, notes, s={}) == "ignored: no note"
def test_an_event_made_from_a_note_is_linked_back(notes):
    n = notes.create({"title": "Meet Alex", "body": "Tuesday at 10"})
    ev = {"detail-type": "calendar.event.created", "detail": {"id": "c1", "data": {"note_id": n["id"], "title": "Meet Alex", "start": "2026-12-29T10:00:00-06:00",
                                                                                   "url": "https://www.google.com/calendar/event?eid=x"}}}
    assert handle_inbox(ev, notes, clock=lambda: MON, s={}) == "linked event"
    got = notes.get(n["id"])
    assert "Event: Meet Alex 2026-12-29 10:00 https://www.google.com/calendar/event?eid=x" in got["body"] and "calendar" in got["labels"]
def test_a_clientrequest_note_is_written_and_its_document_asked_for_once(notes):
    sent = []
    ev = {"detail-type": "clientrequest.note.requested", "detail": {"id": "cr1", "data": {"title": "Acme call", "text": "Acme call\nThey want teachers by department", "doc": True}}}
    assert handle_inbox(ev, notes, clock=lambda: MON, s={}, emit=sent.extend) == "created note and asked for its document"
    n = next(x for x in notes.all() if x["title"] == "Acme call")
    assert n["labels"] == ["from-clientrequest"] and n["source"] == "clientrequest" and n["link"] == "clientrequest:cr1"
    assert sent[0]["type"] == "note.copy.requested" and sent[0]["data"] == {"note_id": n["id"], "title": "Acme call"}
    assert handle_inbox(ev, notes, clock=lambda: MON, s={}, emit=sent.extend) == "duplicate" and len(sent) == 1
    plain = {"detail-type": "clientrequest.note.requested", "detail": {"id": "cr2", "data": {"text": "just a note"}}}
    assert handle_inbox(plain, notes, clock=lambda: MON, s={}, emit=sent.extend) == "created note" and len(sent) == 1
