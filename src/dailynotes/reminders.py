"""Time reminders with repeats (FR-N14). One EventBridge Scheduler schedule per note (exact times, no polling in AWS).
The outbox keeps schedules in step with the notes, so a reminder set by any path (the page, an import, the agent) is scheduled.
When one fires, the reminder Lambda emails Fred, sends note.reminder.due to the suite bus, and queues it for the Mac, which shows a
notification and sends the iMessage (DailyTasks scripts/reminders.py, every 5 minutes).
"""
from __future__ import annotations
import json
from datetime import datetime
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
TZ = "America/Chicago"


def name(note_id: str) -> str:
    return f"note-{note_id}"


def expression(remind: dict) -> str:
    """The Scheduler expression for a reminder (St. Louis time)."""
    at = datetime.strptime(remind["at"], "%Y-%m-%dT%H:%M")
    rep = remind.get("repeat") or "none"
    if rep == "none":
        return f"at({at:%Y-%m-%dT%H:%M}:00)"
    if rep == "daily":
        return f"cron({at.minute} {at.hour} * * ? *)"
    if rep == "weekly":
        return f"cron({at.minute} {at.hour} ? * {DAYS[at.weekday()]} *)"
    if rep == "monthly":
        return f"cron({at.minute} {at.hour} {at.day} * ? *)"
    return f"cron({at.minute} {at.hour} {at.day} {at.month} ? *)"  # yearly


def wanted(note: dict | None, now_local: datetime) -> dict | None:
    """The reminder that should be scheduled for this note, or None (no reminder, archived, deleted, or a one-time one in the past)."""
    if not note or note.get("deleted_at") or note.get("archived"):
        return None
    r = note.get("remind")
    if not r:
        return None
    if (r.get("repeat") or "none") == "none" and r["at"] <= now_local.strftime("%Y-%m-%dT%H:%M"):
        return None
    return r


def sync(note_id: str, remind: dict | None, scheduler, group: str, target_arn: str, role_arn: str) -> str:
    """Create, update or delete the note's schedule. Returns what it did."""
    n = name(note_id)
    if not remind:
        try:
            scheduler.delete_schedule(Name=n, GroupName=group)
            return "deleted"
        except scheduler.exceptions.ResourceNotFoundException:
            return "none"
    args = {"Name": n, "GroupName": group, "ScheduleExpression": expression(remind), "ScheduleExpressionTimezone": TZ,
            "FlexibleTimeWindow": {"Mode": "OFF"}, "State": "ENABLED",
            "Target": {"Arn": target_arn, "RoleArn": role_arn, "Input": json.dumps({"note_id": note_id}),
                       "RetryPolicy": {"MaximumRetryAttempts": 3, "MaximumEventAgeInSeconds": 3600}}}
    if (remind.get("repeat") or "none") == "none":
        args["ActionAfterCompletion"] = "DELETE"
    try:
        scheduler.update_schedule(**args)
        return "updated"
    except scheduler.exceptions.ResourceNotFoundException:
        scheduler.create_schedule(**args)
        return "created"


def changed(old: dict | None, new: dict | None) -> bool:
    """True when the outbox must touch the schedule: the reminder, archive or delete state changed."""
    if not (old or {}).get("remind") and not (new or {}).get("remind"):
        return False
    def k(n):
        return (str((n or {}).get("remind")), bool((n or {}).get("archived")), bool((n or {}).get("deleted_at")), bool(n))
    return k(old) != k(new)
