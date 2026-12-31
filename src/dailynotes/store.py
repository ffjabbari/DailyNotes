"""Notes in one DynamoDB table (Docs/008-data-model.html). The table is passed in, so tests use an in-memory one.

Keys: PK USER#<user>, SK NOTE#<id>; GSI1 (gsi1pk, gsi1sk = UPD#<time>) for recent notes; INBOX#<event id> items make each received
event act once. Version 1 keeps checklist items inside their note and reads to-dos from the notes (fine at one person's size).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

TYPES = ("note", "checklist")
COLORS = ("default", "red", "orange", "yellow", "green", "teal", "blue", "purple", "gray")
SOURCES = ("typed", "voice", "meeting", "document", "task", "import", "contact", "clientrequest")
MAX_TITLE, MAX_BODY, MAX_ITEMS, MAX_LABELS = 200, 20_000, 200, 20
REPEATS = ("none", "daily", "weekly", "monthly", "yearly")
def clean_remind(r) -> dict | None:
    """A time reminder in St. Louis time: {"at": "YYYY-MM-DDTHH:MM", "repeat": one of REPEATS}, or None."""
    if not r:
        return None
    if not isinstance(r, dict):
        raise NoteError("reminder must be an object with at and repeat")
    try:
        at = datetime.strptime(str(r.get("at", ""))[:16], "%Y-%m-%dT%H:%M").strftime("%Y-%m-%dT%H:%M")
    except ValueError as exc:
        raise NoteError(f"bad reminder time {r.get('at')!r}") from exc
    rep = r.get("repeat") or "none"
    if rep not in REPEATS:
        raise NoteError(f"repeat must be one of {REPEATS}")
    return {"at": at, "repeat": rep}


class Table(Protocol):
    def put(self, item: dict, if_absent: bool = False) -> bool: ...
    def get(self, pk: str, sk: str) -> dict | None: ...
    def delete(self, pk: str, sk: str) -> None: ...
    def query(self, pk: str, sk_prefix: str = "") -> list[dict]: ...


def now_iso(clock=None) -> str:
    return (clock() if clock else datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


class NoteError(ValueError):
    pass


def clean_note(n: dict) -> dict:
    """Validate and normalize what a person or an agent sends; refuse anything else."""
    t = n.get("type", "note")
    if t not in TYPES:
        raise NoteError(f"type must be one of {TYPES}")
    title, body = str(n.get("title", "")).strip(), str(n.get("body", "")).strip()
    if len(title) > MAX_TITLE or len(body) > MAX_BODY:
        raise NoteError("title or body too long")
    items = []
    for i in (n.get("items") or [])[:MAX_ITEMS]:
        text = str(i.get("text", "")).strip()
        if not text:
            continue
        due = i.get("due")
        if due:
            try:
                due = date.fromisoformat(str(due)[:10]).isoformat()
            except ValueError as exc:
                raise NoteError(f"bad due date {due!r}") from exc
        src = i.get("source", "typed")
        items.append({"text": text[:500], "done": bool(i.get("done", False)), "due": due or None, "owner": str(i.get("owner") or "")[:80] or None,
                      "source": src if src in SOURCES else "typed", "link": str(i.get("link") or "")[:300] or None})
    if t == "note" and items:
        t = "checklist"
    if not (title or body or items):
        raise NoteError("a note needs a title, text or a checklist item")
    labels = sorted({str(x).strip().lower()[:40] for x in (n.get("labels") or []) if str(x).strip()})[:MAX_LABELS]
    color = n.get("color", "default")
    src = n.get("source", "typed")
    return {"type": t, "title": title, "body": body, "items": items, "labels": labels, "color": color if color in COLORS else "default",
            "pinned": bool(n.get("pinned", False)), "archived": bool(n.get("archived", False)), "source": src if src in SOURCES else "typed",
            "link": str(n.get("link") or "")[:300] or None, "remind": clean_remind(n.get("remind"))}


def public(item: dict) -> dict:
    """What the page sees: no keys, no embedding."""
    return {k: v for k, v in item.items() if k not in ("PK", "SK", "gsi1pk", "gsi1sk", "emb", "ttl")}


def text_for_search(n: dict) -> str:
    return "\n".join([n.get("title", ""), n.get("body", ""), *[i["text"] for i in n.get("items", [])], " ".join(n.get("labels", []))]).strip()


@dataclass
class Notes:
    table: Table
    user: str = "fred"
    embed: Any = None  # text -> bytes (float32 vector); None in tests that don't need search
    clock: Any = None

    @property
    def pk(self) -> str:
        return f"USER#{self.user}"

    def _save(self, note_id: str, data: dict, created: str, version: int) -> dict:
        ts = now_iso(self.clock)
        item = {"PK": self.pk, "SK": f"NOTE#{note_id}", "gsi1pk": self.pk, "gsi1sk": f"UPD#{ts}#{note_id}", "id": note_id,
                **data, "created": created, "updated": ts, "version": version, "deleted_at": None}
        if self.embed:
            item["emb"] = self.embed(text_for_search(item))
        self.table.put(item)
        return item

    def create(self, n: dict, created: str | None = None) -> dict:
        note_id = f"n{secrets.token_hex(6)}"
        return self._save(note_id, clean_note(n), created or now_iso(self.clock), 1)

    def get(self, note_id: str) -> dict | None:
        item = self.table.get(self.pk, f"NOTE#{note_id}")
        return item if item and not item.get("deleted_at") else None

    def update(self, note_id: str, changes: dict) -> dict:
        old = self.get(note_id)
        if not old:
            raise NoteError("no such note")
        merged = {**{k: old.get(k) for k in ("type", "title", "body", "items", "labels", "color", "pinned", "archived", "source", "link", "remind")}, **changes}
        return self._save(note_id, clean_note(merged), old["created"], int(old.get("version", 1)) + 1)

    def delete(self, note_id: str, keep_days: int = 30) -> None:
        old = self.get(note_id)
        if not old:
            raise NoteError("no such note")
        ts = now_iso(self.clock)
        gone = (self.clock() if self.clock else datetime.now(UTC)) + timedelta(days=keep_days)
        self.table.put({**old, "deleted_at": ts, "updated": ts, "ttl": int(gone.timestamp()), "version": int(old.get("version", 1)) + 1})

    def toggle_item(self, note_id: str, index: int) -> dict:
        old = self.get(note_id)
        if not old or not 0 <= index < len(old.get("items", [])):
            raise NoteError("no such checklist item")
        items = [dict(i) for i in old["items"]]
        items[index]["done"] = not items[index]["done"]
        return self.update(note_id, {"items": items})

    def all(self, include_archived: bool = True) -> list[dict]:
        notes = [n for n in self.table.query(self.pk, "NOTE#") if not n.get("deleted_at")]
        if not include_archived:
            notes = [n for n in notes if not n.get("archived")]
        return notes  # unordered; recent() sorts

    def recent(self, label: str | None = None, include_archived: bool = False) -> list[dict]:
        notes = self.all(include_archived)
        if label:
            notes = [n for n in notes if label.lower() in n.get("labels", [])]
        pinned = sorted([n for n in notes if n.get("pinned")], key=lambda n: n["updated"], reverse=True)
        rest = sorted([n for n in notes if not n.get("pinned")], key=lambda n: n["updated"], reverse=True)
        return pinned + rest

    def todos(self, until: date | None = None, open_only: bool = True) -> list[dict]:
        """Checklist items with a due date (on or before until), with their note."""
        out = []
        for n in self.all(include_archived=False):
            for i, it in enumerate(n.get("items", [])):
                if open_only and it.get("done"):
                    continue
                if it.get("due") and (until is None or it["due"] <= until.isoformat()):
                    out.append({"note_id": n["id"], "note_title": n.get("title", ""), "index": i, **it})
        return sorted(out, key=lambda t: (t["due"], t["text"]))

    def labels(self) -> list[str]:
        return sorted({lb for n in self.all() for lb in n.get("labels", [])})
    def seen_event(self, event_id: str, days: int = 7) -> bool:
        """True if this event was already handled; otherwise record it (a conditional write) and return False."""
        gone = (self.clock() if self.clock else datetime.now(UTC)) + timedelta(days=days)
        return not self.table.put({"PK": f"INBOX#{event_id}", "SK": "META", "ttl": int(gone.timestamp())}, if_absent=True)

    def export(self) -> dict:
        return {"exported": now_iso(self.clock), "notes": [public(n) for n in self.recent(include_archived=True)]}
