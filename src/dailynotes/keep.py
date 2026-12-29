"""Import Google Keep from a Takeout export (FR-N13, IU-50). Takeout gives one JSON file per note in Takeout/Keep/.
The page reads the files and sends them in small batches; this code maps each one to a DailyNotes note and imports it once.
Images and drawings are skipped in version 1 (their text is not searchable yet, FR-N17).
"""
from __future__ import annotations
import hashlib
from datetime import UTC, datetime
from dailynotes.store import NoteError, Notes
COLORS = {"RED": "red", "ORANGE": "orange", "YELLOW": "yellow", "GREEN": "green", "TEAL": "teal", "BLUE": "blue", "CERULEAN": "blue",
          "PURPLE": "purple", "PINK": "purple", "BROWN": "orange", "GRAY": "gray"}
MAX_BATCH = 50


def usec_iso(v) -> str | None:
    try:
        return datetime.fromtimestamp(int(v) / 1_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def key(k: dict) -> str:
    """A stable ID for one Keep note, so importing the same export twice adds nothing."""
    raw = f"{k.get('createdTimestampUsec', '')}|{k.get('title', '')}|{k.get('textContent', '')[:200]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def to_note(k: dict) -> dict | None:
    """One Keep JSON object to note fields; None for trashed or empty notes."""
    if not isinstance(k, dict) or k.get("isTrashed"):
        return None
    items = [{"text": str(i.get("text", "")), "done": bool(i.get("isChecked")), "source": "import"}
             for i in (k.get("listContent") or []) if isinstance(i, dict) and str(i.get("text", "")).strip()]
    title, body = str(k.get("title", "")).strip(), str(k.get("textContent", "")).strip()
    if not (title or body or items):
        return None
    return {"type": "checklist" if items else "note", "title": title[:200], "body": body[:20_000], "items": items,
            "labels": [str(lb.get("name", "")) for lb in (k.get("labels") or []) if isinstance(lb, dict)] + ["keep"],
            "color": COLORS.get(str(k.get("color", "")).upper(), "default"), "pinned": bool(k.get("isPinned")),
            "archived": bool(k.get("isArchived")), "source": "import", "link": f"keep:{key(k)}"}


def import_batch(notes: Notes, batch: list) -> dict:
    if not isinstance(batch, list) or len(batch) > MAX_BATCH:
        raise NoteError(f"send a list of at most {MAX_BATCH} Keep notes")
    done = {"imported": 0, "already": 0, "skipped": 0}
    for k in batch:
        n = to_note(k)
        if not n:
            done["skipped"] += 1
            continue
        if notes.seen_event(f"keep-{key(k)}", days=3650):
            done["already"] += 1
            continue
        notes.create(n, created=usec_iso(k.get("createdTimestampUsec")))
        done["imported"] += 1
    return done
