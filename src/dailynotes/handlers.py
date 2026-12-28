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
from datetime import UTC, date, datetime, timedelta

from dailynotes import agent
from dailynotes.store import NoteError, Notes, public

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("America/Chicago")
except Exception:  # noqa: BLE001
    from datetime import timezone

    TZ = timezone(timedelta(hours=-6))

API_PREFIX = "/docs2/dailynotes/api"


def today(clock=None) -> date:
    return (clock() if clock else datetime.now(UTC)).astimezone(TZ).date()


def resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(body, default=str)}


# ---------- API ----------

def route(method: str, path: str, query: dict, body: dict, notes: Notes, model, embed, s: dict, clock=None) -> tuple[int, object]:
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
                            aws.bedrock_model(s["agent/model"]), notes.embed, s)
        return resp(status, out)
    except (NoteError, ValueError) as exc:
        return resp(400, {"error": str(exc)[:300]})


# ---------- Outbox: table changes become suite events ----------

def stream_to_events(records: list[dict]) -> list[dict]:
    """DynamoDB stream records for notes become daily-event/1 events: no bodies, just IDs, titles, labels and to-do changes."""
    from boto3.dynamodb.types import TypeDeserializer

    des = TypeDeserializer()

    def img(r, k):
        raw = r.get("dynamodb", {}).get(k)
        # Skip binary attributes (the search vector arrives as base64 text in stream records; events never carry it).
        return {a: des.deserialize(v) for a, v in raw.items() if not ({"B", "BS"} & set(v))} if raw else None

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


def outbox_handler(event, context):
    from dailynotes import aws

    entries = stream_to_events(event.get("Records", []))
    if entries:
        aws.put_events(entries)
    return {"sent": len(entries)}


# ---------- Inbox: suite events become to-dos, once ----------

def handle_inbox(ev: dict, notes: Notes, clock=None) -> str:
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
        return "created to-do"
    return "ignored"


def inbox_handler(event, context):
    from dailynotes import aws

    if event.get("detail-type") == "dailytask.task.warn" and str(aws.settings(prefix="/daily/suite/integrations/").get("IU-40/enabled", "true")) != "true":
        return "IU-40 is turned off in settings"
    return handle_inbox(event, Notes(aws.DynamoTable(os.environ["TABLE_NAME"])))


# ---------- Morning digest: a dailytask/1 task ----------

def digest(notes: Notes, clock=None) -> dict:
    t = today(clock)
    due = notes.todos(until=t)
    overdue = [x for x in due if x["due"] < t.isoformat()]
    since = (datetime.now(UTC) if not clock else clock()) - timedelta(days=1)
    cutoff = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    new_from_apps = [n for n in notes.all(include_archived=False) if n.get("source") not in ("typed", "voice") and n.get("created", "") >= cutoff]
    rows = [[x["due"], x["text"], x["note_title"]] for x in due[:50]]
    summary = f"{len(due)} due today or earlier ({len(overdue)} overdue), {len(new_from_apps)} new from other apps"
    return {"standard": "dailytask/1", "status": "warn" if overdue else "ok", "summary": summary[:200], "widget": "table",
            "data": {"columns": ["Due", "To-do", "Note"], "rows": rows},
            "links": [{"title": "Open DailyNotes", "url": "https://ffjconsultingllc.com/docs2/dailynotes/"}]}


def digest_handler(event, context):
    from dailynotes import aws

    if not (isinstance(event, dict) and event.get("standard") == "dailytask/1"):
        return {"error": "this Lambda answers dailytask/1 events only"}
    return digest(Notes(aws.DynamoTable(os.environ["TABLE_NAME"])))
