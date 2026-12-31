"""Lambda entry points: the API (behind the website's sign-in), the outbox (table changes to events), the inbox (events to to-dos),
and the morning digest (a dailytask/1 task). The logic is in plain functions that take their dependencies, so tests run them directly.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import time
from datetime import UTC, date, datetime, timedelta

from dailynotes import agent, keep, reminders
from dailynotes.store import NoteError, Notes, clean_note, now_iso, public

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("America/Chicago")
except Exception:  # noqa: BLE001
    from datetime import timezone

    TZ = timezone(timedelta(hours=-6))

API_PREFIX = "/docs2/dailynotes/api"
SEND_RE = re.compile(r"/notes/(n[0-9a-f]{12})/send")
def feature(s: dict, name: str) -> bool:
    """1b features default to on; a setting of anything but "true" turns one off."""
    return str(s.get(f"features/{name}/enabled", "true")) == "true"
def send_note(note: dict, to: str, model, emit, clock=None) -> dict:
    """FR-N16: a meeting found in the note goes to DailyCalendar as a draft (IU-02); the note goes to DailyDocuments (IU-03).
    Both apps read these events from the suite bus (archived there until they are built). Events carry IDs and titles, not note text."""
    base = {"spec": "daily-event/1", "source": "dailynotes", "time": now_iso(clock), "user": "fred", "origin": "suite",
            "subject": f"dailynotes:note:{note['id']}", "id": f"evt-{secrets.token_hex(8)}", "correlation_id": f"corr-{secrets.token_hex(4)}"}
    if to == "calendar":
        draft = agent.find_meeting(note, today(clock), model)
        if not draft:
            return {"sent": False, "reply": "I found no meeting with a date in this note."}
        emit([{**base, "type": "note.meeting.detected", "data": {"note_id": note["id"], "title": note.get("title", ""), "draft": draft}}])
        when = f"{draft['date']} {draft['time'] or '(no time)'}"
        return {"sent": True, "draft": draft, "reply": f"Sent a draft meeting to DailyCalendar: {draft['title']}, {when}. It waits there for your OK."}
    if to == "documents":
        emit([{**base, "type": "note.promote.requested", "data": {"note_id": note["id"], "title": note.get("title", "")}}])
        return {"sent": True, "reply": "Sent to DailyDocuments; it will become a document linked to this note."}
    raise NoteError("send to calendar or documents")


def today(clock=None) -> date:
    return (clock() if clock else datetime.now(UTC)).astimezone(TZ).date()


def resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(body, default=str)}


# ---------- API ----------

def aws_line(run: dict | None) -> dict | None:
    """From this morning's Daily Tasks run: the AWS costs task as one short line and two numbers for the website strip."""
    for t in (run or {}).get("tasks", []):
        r = t.get("result") or {}
        d = r.get("data") or {}
        if t.get("app") == "costaware" and t.get("task") == "aws-costs" and isinstance(d.get("columns"), list):
            cols = d["columns"]
            try:
                mtd = cols.index("Month to date")
            except ValueError:
                return {"line": r.get("summary", ""), "status": t.get("status")}
            share = cols.index("Projected share") if "Projected share" in cols else None
            total = round(sum(float(row[mtd] or 0) for row in d.get("rows", []) if isinstance(row[mtd], int | float)), 2)
            top = max((row for row in d.get("rows", []) if share is not None and str(row[share]).endswith("%")),
                      key=lambda row: float(str(row[share]).rstrip("%")), default=None)
            return {"total_month": total, "top_account": top[0] if top else None, "top_share": top[share] if top else None,
                    "line": r.get("summary", ""), "status": t.get("status")}
    return None


def messages(notes: Notes, days: int = 7) -> list[dict]:
    """Contact-form messages (newest first) still waiting for a reply, from the last week."""
    out = []
    for n in notes.recent(label="messages"):
        open_reply = any(not i.get("done") for i in n.get("items", []))
        if n.get("source") == "contact" and open_reply:
            out.append({"id": n["id"], "title": n.get("title", ""), "created": n.get("created", "")})
    return out[:20]


def summary(notes: Notes, run: dict | None, clock=None) -> dict:
    t = today(clock)
    due = notes.todos(until=t)
    msgs = messages(notes)
    return {"signed_in": True, "date": t.isoformat(), "aws": aws_line(run),
            "todos_due": len(due), "overdue": sum(1 for x in due if x["due"] < t.isoformat()),
            "messages_new": len(msgs), "latest_message": msgs[0]["title"] if msgs else None,
            "morning_run": (run or {}).get("summary")}


def route(method: str, path: str, query: dict, body: dict, notes: Notes, model, embed, s: dict, clock=None, latest=None,  # noqa: C901
          emit=None, put_setting=None) -> tuple[int, object]:
    """Every API call. Paths are relative to /docs2/dailynotes/api."""
    m = re.fullmatch(r"/notes/(n[0-9a-f]{12})(/items/(\d+)/toggle)?", path)
    if method == "GET" and path == "/notes":
        return 200, [public(n) for n in notes.recent(label=query.get("label"), include_archived=query.get("archived") == "true")]
    if method == "POST" and path == "/notes":
        return 201, public(notes.create({**body, "source": "typed"}))
    if m and method == "PUT" and not m.group(2):
        return 200, public(notes.update(m.group(1), body))
    if m and method == "DELETE" and not m.group(2):
        notes.delete(m.group(1), int(s.get("retention/deleted-days", "30")))
        return 200, {"deleted": m.group(1)}
    if m and method == "POST" and m.group(2):
        return 200, public(notes.toggle_item(m.group(1), int(m.group(3))))
    if method == "GET" and path == "/todos":
        return 200, notes.todos(until=today(clock) + timedelta(days=int(query.get("days", "7"))))
    if method == "POST" and path == "/capture":
        if str(s.get("features/capture/enabled")) != "true":
            return 403, {"error": "capture is turned off in settings"}
        note, reply = agent.capture(str(body.get("text", "")), today(clock), model, source="voice" if body.get("voice") else "typed")
        return 201, {"note": public(notes.create(note)), "reply": reply}
    if method == "GET" and path == "/search":
        q = str(query.get("q", "")).strip()
        if not q:
            return 200, []
        top = agent.rank(agent.unpack(embed(q)) if embed else None, q, notes.all(), k=20)
        return 200, [{"score": round(sc, 3), **public(n)} for sc, n in top]
    if method == "POST" and path == "/ask":
        if str(s.get("features/ask/enabled")) != "true":
            return 403, {"error": "ask is turned off in settings"}
        q = str(body.get("question", "")).strip()
        if not q:
            raise NoteError("ask a question")
        top = agent.rank(agent.unpack(embed(q)) if embed else None, q, notes.all())
        return 200, agent.answer(q, top, model)
    if method == "GET" and path == "/summary":
        return 200, summary(notes, latest() if latest else None, clock)
    if method == "POST" and path == "/import":
        if not feature(s, "import"):
            return 403, {"error": "import is turned off in settings"}
        return 200, keep.import_batch(notes, body.get("notes"))
    if method == "POST" and path == "/suggest":
        if not feature(s, "autolabel"):
            return 403, {"error": "suggestions are turned off in settings"}
        draft = {**clean_note({**body, "source": "typed"}), "id": str(body.get("id") or "")}
        return 200, agent.suggest(draft, notes.all(include_archived=False), notes.labels(), model, embed)
    sm = SEND_RE.fullmatch(path)
    if sm and method == "POST":
        if not feature(s, "send"):
            return 403, {"error": "sending is turned off in settings"}
        note = notes.get(sm.group(1))
        if not note:
            raise NoteError("no such note")
        return 200, send_note(note, str(body.get("to", "")), model, emit or (lambda e: None), clock)
    if method == "GET" and path == "/phone":
        return 200, [{"kind": k, "label": v, "on": phone_on(s, k)} for k, v in PHONE_KINDS.items()]
    if method == "PUT" and path == "/phone":
        k = str(body.get("kind", ""))
        if k not in PHONE_KINDS or not isinstance(body.get("on"), bool):
            raise NoteError("send a kind and on: true or false")
        if put_setting is None:
            raise NoteError("settings can't be changed here")
        put_setting(f"phone/{k}", "true" if body["on"] else "false")
        return 200, {"kind": k, "on": body["on"]}
    if method == "POST" and path == "/phone/test":
        to_phone(notes, "test", "Test from DailyNotes", "If this reached your iPhone, phone messages work.", clock=clock)
        return 200, {"queued": True, "reply": "Queued. It reaches your iPhone within 5 minutes if the Mac is awake."}
    if method == "GET" and path == "/export":
        return 200, notes.export()
    if method == "GET" and path == "/settings":
        return 200, {k: v for k, v in s.items() if not k.startswith("secret")}
    return 404, {"error": "not found"}


def api_handler(event, context):  # Lambda function URL, reached only through CloudFront behind the sign-in
    from dailynotes import aws

    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if not hmac.compare_digest(headers.get("x-origin-secret", ""), os.environ["ORIGIN_SECRET"]):
        return resp(403, {"error": "forbidden"})
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    raw = event.get("rawPath", "")
    path = raw[len(API_PREFIX):] if raw.startswith(API_PREFIX) else raw
    body = event.get("body") or ""
    if event.get("isBase64Encoded") and body:
        body = base64.b64decode(body).decode()
    try:
        data = json.loads(body) if body else {}
        if not isinstance(data, dict):
            raise NoteError("send a JSON object")
        s = aws.settings()
        notes = Notes(aws.DynamoTable(os.environ["TABLE_NAME"]), embed=aws.bedrock_embed(s["agent/embed-model"]))
        status, out = route(method, path, event.get("queryStringParameters") or {}, data, notes,
                            aws.bedrock_model(s["agent/model"]), notes.embed, s, latest=aws.latest_run, emit=aws.put_events,
                            put_setting=aws.put_setting)
        return resp(status, out)
    except (NoteError, ValueError) as exc:
        return resp(400, {"error": str(exc)[:300]})


# ---------- Outbox: table changes become suite events ----------

def img(r: dict, k: str) -> dict | None:
    """One image (NewImage or OldImage) of a stream record as plain values."""
    from boto3.dynamodb.types import TypeDeserializer
    des = TypeDeserializer()
    raw = r.get("dynamodb", {}).get(k)
    # Skip binary attributes (the search vector arrives as base64 text in stream records; events never carry it).
    return {a: des.deserialize(v) for a, v in raw.items() if not ({"B", "BS"} & set(v))} if raw else None
def stream_to_events(records: list[dict]) -> list[dict]:
    """DynamoDB stream records for notes become daily-event/1 events: no bodies, just IDs, titles, labels and to-do changes."""
    out = []
    for r in records:
        new, old = img(r, "NewImage"), img(r, "OldImage")
        cur = new or old or {}
        if not str(cur.get("SK", "")).startswith("NOTE#"):
            continue
        nid, ts = cur.get("id"), cur.get("updated") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        kind = "note.deleted" if (new and new.get("deleted_at") and not (old or {}).get("deleted_at")) or not new else ("note.created" if not old else "note.updated")
        base = {"spec": "daily-event/1", "source": "dailynotes", "time": ts, "user": "fred", "subject": f"dailynotes:note:{nid}", "origin": "suite",
                "correlation_id": f"corr-{secrets.token_hex(4)}"}
        out.append({**base, "id": f"evt-{r.get('eventID', secrets.token_hex(6))}", "type": kind,
                    "data": {"title": cur.get("title", ""), "type": cur.get("type"), "labels": list(cur.get("labels") or []), "version": int(cur.get("version") or 0)}})
        if new and kind != "note.deleted" and "agenda" in (new.get("labels") or []) and "agenda" not in ((old or {}).get("labels") or []):
            out.append({**base, "id": f"evt-{r.get('eventID', '')}-agenda", "type": "note.agenda.item.added",  # IU-04
                        "data": {"note_id": nid, "title": cur.get("title", "")}})
        if new and kind != "note.deleted":
            before = {(i.get("text"), i.get("due")): bool(i.get("done")) for i in ((old or {}).get("items") or [])}
            for idx, i in enumerate(new.get("items") or []):
                key = (i.get("text"), i.get("due"))
                if not i.get("due"):
                    continue
                if key not in before:
                    t = "note.todo.created"
                elif bool(i.get("done")) and not before[key]:
                    t = "note.todo.completed"
                else:
                    continue
                out.append({**base, "id": f"evt-{r.get('eventID', '')}-{idx}", "type": t,
                            "data": {"note_id": nid, "index": idx, "text": i.get("text"), "due": i.get("due"), "link": i.get("link")}})
    return out


def schedule_changes(records: list[dict], clock=None) -> dict[str, dict | None]:
    """Notes whose reminder must be (re)scheduled or removed: note ID to the reminder wanted now (None removes it)."""
    now_local = (clock() if clock else datetime.now(UTC)).astimezone(TZ).replace(tzinfo=None)
    out: dict[str, dict | None] = {}
    for r in records:
        new, old = img(r, "NewImage"), img(r, "OldImage")
        cur = new or old or {}
        if str(cur.get("SK", "")).startswith("NOTE#") and reminders.changed(old, new):
            out[cur["id"]] = reminders.wanted(new, now_local)
    return out
def outbox_handler(event, context):
    from dailynotes import aws
    records = event.get("Records", [])
    entries = stream_to_events(records)
    if entries:
        aws.put_events(entries)
    synced = {}
    changes = schedule_changes(records)
    if changes:
        import boto3
        sch = boto3.client("scheduler")
        for nid, r in changes.items():
            synced[nid] = reminders.sync(nid, r, sch, os.environ["SCHEDULE_GROUP"], os.environ["REMINDER_ARN"], os.environ["SCHEDULER_ROLE_ARN"])
    return {"sent": len(entries), "schedules": synced}
# ---------- The phone queue: the Mac pulls it every 5 minutes and sends each item as a notification and an iMessage ----------
QUEUE_PK = "REMIND#fred"
PHONE_KINDS = {"reminders": "Reminders", "messages": "New website messages", "warnings": "Daily task warnings (for example AWS costs over budget)",
               "briefings": "Meeting briefings, 10 minutes before (DailyCalendar)"}
APP_URL = "https://ffjconsultingllc.com/docs2/dailynotes/"
def phone_on(s: dict, kind: str) -> bool:
    return str(s.get(f"phone/{kind}", "true")) == "true"
def to_phone(notes: Notes, kind: str, headline: str, text: str = "", url: str = APP_URL, note_id: str = "", clock=None) -> dict:
    """Queue one message for Fred's iPhone (kept 2 days if the Mac is asleep)."""
    ts = now_iso(clock)
    gone = (clock() if clock else datetime.now(UTC)) + timedelta(days=2)
    msg = {"kind": kind, "headline": headline[:120], "title": headline[:120], "text": text[:300], "url": url, "note_id": note_id}
    notes.table.put({"PK": QUEUE_PK, "SK": f"Q#{ts}#{time.time_ns():020d}", **msg, "time": ts, "ttl": int(gone.timestamp())})
    return msg
def fire(note_id: str, notes: Notes, clock=None, phone: bool = True) -> dict | None:
    """A reminder is due: queue it for the phone (unless switched off) and return what to tell Fred."""
    note = notes.get(note_id)
    if not note or note.get("archived") or not note.get("remind"):
        return None
    todo = next((i["text"] for i in note.get("items", []) if not i.get("done")), "")
    msg = {"note_id": note_id, "title": note.get("title") or "(untitled)", "text": (todo or note.get("body", ""))[:300],
           "url": f"{APP_URL}#note-{note_id}"}
    if phone:
        to_phone(notes, "reminders", f"Reminder: {msg['title']}", msg["text"], msg["url"], note_id, clock)
    return msg
def pull(notes: Notes) -> list[dict]:
    """The Mac takes the queued reminders (each once)."""
    out = []
    for q in sorted(notes.table.query(QUEUE_PK, "Q#"), key=lambda x: x["SK"]):
        notes.table.delete(QUEUE_PK, q["SK"])
        out.append({k: q[k] for k in ("kind", "headline", "note_id", "title", "text", "url", "time") if k in q})
    return out
def reminder_handler(event, context):
    from dailynotes import aws
    notes = Notes(aws.DynamoTable(os.environ["TABLE_NAME"]))
    if isinstance(event, dict) and event.get("action") == "pull":
        return {"reminders": pull(notes)}
    if not feature(aws.settings(), "reminders"):
        return {"skipped": "reminders are turned off in settings"}
    msg = fire(str((event or {}).get("note_id", "")), notes, phone=phone_on(aws.settings(), "reminders"))
    if not msg:
        return {"skipped": "no such note or no reminder"}
    import boto3
    boto3.client("sns").publish(TopicArn=os.environ["TOPIC_ARN"], Subject=f"Reminder: {msg['title']}"[:99],
                                Message=f"{msg['title']}\n{msg['text']}\n\n{msg['url']}")
    aws.put_events([{"spec": "daily-event/1", "source": "dailynotes", "type": "note.reminder.due", "id": f"evt-{secrets.token_hex(8)}",
                     "time": now_iso(), "user": "fred", "origin": "suite", "subject": f"dailynotes:note:{msg['note_id']}",
                     "data": {"note_id": msg["note_id"], "title": msg["title"]}}])
    return {"fired": msg["note_id"]}


# ---------- Inbox: suite events become to-dos, once ----------

def handle_inbox(ev: dict, notes: Notes, clock=None, s: dict | None = None, emit=None) -> str:
    """IU-40: a daily task that warns becomes a to-do due today, exactly once per event."""
    detail = ev.get("detail") or {}
    event_id = detail.get("id") or ev.get("id")
    if not event_id:
        return "ignored: no id"
    if notes.seen_event(event_id):
        return "duplicate"
    if ev.get("detail-type") == "dailytask.task.warn":
        d = detail.get("data") or {}
        notes.create({"type": "checklist", "title": f"Look at: {d.get('title', 'a daily task')}", "labels": ["dailytasks"], "source": "task",
                      "body": str(d.get("summary", ""))[:1000],
                      "items": [{"text": f"Look at {d.get('title', 'the task')}: {d.get('summary', '')}"[:300], "due": today(clock).isoformat(),
                                 "source": "task", "link": f"dailytasks:task:{d.get('app')}/{d.get('task')}"}],
                      "link": f"dailytasks:task:{d.get('app')}/{d.get('task')}"})
        if phone_on(s or {}, "warnings"):
            to_phone(notes, "warnings", f"Daily task warning: {d.get('title', 'a daily task')}"[:120], str(d.get("summary", "")), clock=clock)
        return "created to-do"
    if ev.get("detail-type") == "contact.message.received":
        d = detail.get("data") or {}
        name, email = str(d.get("name", "someone"))[:80], str(d.get("email", ""))[:120]
        notes.create({"type": "checklist", "title": f"Message from {name}", "labels": ["messages"], "source": "contact",
                      "body": f"{str(d.get('message', ''))[:4000]}\n\nFrom: {name} <{email}>\nPage: {str(d.get('page', ''))[:200]}",
                      "items": [{"text": f"Reply to {name} ({email})"[:300], "due": today(clock).isoformat(), "source": "contact",
                                 "link": f"website:contact:{detail.get('id', '')}"}],
                      "link": f"website:contact:{detail.get('id', '')}"})
        if phone_on(s or {}, "messages"):
            to_phone(notes, "messages", f"Website message from {name}", f"{str(d.get('message', ''))[:240]} ({email})",
                     f"{APP_URL}#messages", clock=clock)
        return "created message"
    if ev.get("detail-type") == "clientrequest.note.requested":  # Fred's ":note" / ":doc" command in a ClientRequest session
        d = detail.get("data") or {}
        text = str(d.get("text", "")).strip()[:20000]
        if not text:
            return "ignored: empty note"
        title = str(d.get("title") or text.splitlines()[0])[:200]
        n = notes.create({"type": "note", "title": title, "body": text, "labels": ["from-clientrequest"], "source": "clientrequest",
                          "link": f"clientrequest:{event_id}"})
        if d.get("doc") and emit:  # a Google Doc with the same content, linked both ways (DailyDocuments adds the link back here)
            emit([{"spec": "daily-event/1", "source": "dailynotes", "type": "note.copy.requested", "id": f"evt-{secrets.token_hex(8)}",
                   "time": now_iso(clock), "user": "fred", "origin": "suite", "subject": f"dailynotes:note:{n['id']}",
                   "data": {"note_id": n["id"], "title": title}}])
        return "created note" + (" and asked for its document" if d.get("doc") else "")
    if ev.get("detail-type") in ("document.created", "calendar.event.created"):  # back links: the document (IU-03) or event (IU-02) made from this note
        d = detail.get("data") or {}
        note = notes.get(str(d.get("note_id") or ""))
        if not note or not str(d.get("url", "")).startswith("https://"):
            return "ignored: no note"
        doc = ev["detail-type"] == "document.created"
        body = (note.get("body") or "").rstrip()
        line = f"Document: {d.get('title', 'document')} {d['url']}" if doc else f"Event: {d.get('title', 'event')} {str(d.get('start', ''))[:16].replace('T', ' ')} {d['url']}"
        if line not in body:
            notes.update(note["id"], {"body": f"{body}\n\n{line}".strip(), "labels": sorted({*note.get("labels", []), "document" if doc else "calendar"})})
        return "linked document" if doc else "linked event"
    return "ignored"
def inbox_handler(event, context):
    from dailynotes import aws

    s = aws.settings(prefix="/daily/suite/integrations/")
    if event.get("detail-type") == "dailytask.task.warn" and str(s.get("IU-40/enabled", "true")) != "true":
        return "IU-40 is turned off in settings"
    if event.get("detail-type") == "contact.message.received" and str(s.get("IU-60/enabled", "true")) != "true":
        return "IU-60 is turned off in settings"
    return handle_inbox(event, Notes(aws.DynamoTable(os.environ["TABLE_NAME"])), s=aws.settings(), emit=aws.put_events)


# ---------- Morning digest: a dailytask/1 task ----------

def digest(notes: Notes, clock=None) -> dict:  # noqa: C901
    t = today(clock)
    due = notes.todos(until=t)
    overdue = [x for x in due if x["due"] < t.isoformat()]
    since = (datetime.now(UTC) if not clock else clock()) - timedelta(days=1)
    cutoff = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    new_from_apps = [n for n in notes.all(include_archived=False) if n.get("source") not in ("typed", "voice") and n.get("created", "") >= cutoff]
    rows = [[x["due"], x["text"], x["note_title"]] for x in due[:50]]
    msgs = messages(notes)
    summary = f"{len(due)} due today or earlier ({len(overdue)} overdue), {len(msgs)} new message{'s' if len(msgs) != 1 else ''}, " \
              f"{len(new_from_apps)} new from other apps"
    return {"standard": "dailytask/1", "status": "warn" if overdue else "ok", "summary": summary[:200], "widget": "table",
            "data": {"columns": ["Due", "To-do", "Note"], "rows": rows},
            "links": [{"title": "Open DailyNotes", "url": "https://ffjconsultingllc.com/docs2/dailynotes/"}]}


def digest_handler(event, context):
    from dailynotes import aws

    if not (isinstance(event, dict) and event.get("standard") == "dailytask/1"):
        return {"error": "this Lambda answers dailytask/1 events only"}
    return digest(Notes(aws.DynamoTable(os.environ["TABLE_NAME"])))
