"""Private, deterministic commands. All resource selection stays local."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from igris.tasks.store import TaskStore

_PREFIX = r"(?:(?:hey\s+)?igris[,:!]?\s+)?(?:please\s+)?"
_NUMBERS = "one two three four five six seven eight nine ten fifteen twenty thirty"
_COUNTS = dict(zip(_NUMBERS.split(), [*range(1, 11), 15, 20, 30], strict=True))
_AMOUNT = r"(?:[1-9]\d{0,5}|" + "|".join(_COUNTS) + ")"
QUICK = re.compile(
    _PREFIX + r"(?P<action>(?:set|start)(?: a)? "
    rf"(?:(?P<length>{_AMOUNT}[ -](?:second|minute|hour)s?) )?timer|add(?: a)? task|"
    r"save note|open note|show(?: my)? tasks|list(?: my)? tasks|reschedule task)"
    r"(?:\s*:\s*|\s+|$)(?P<body>.*)",
    re.I,
)
_DURATION = re.compile(
    rf"(?:for\s+)?({_AMOUNT})[ -]*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)",
    re.I,
)
_PAIR = re.compile(
    r"(?P<duration>.*?)\band add (?:"
    r"(?:a )?task (?P<direct>.+)|(?P<suffix>.+) to my tasks)",
    re.I,
)
_MULTIPLE = re.compile(
    r"(?:[;\n]|\b(?:and|then)\s+(?:then\s+)?(?:send|add|delete|set|start|open|"
    r"run|save|move|invite|email|schedule|share|post|cancel|remind)\b)",
    re.I,
)


def quick_action(
    text: str, store: TaskStore | None, allowed: bool, request_id: str = ""
) -> str | None:
    match = QUICK.fullmatch(text.strip())
    if not match:
        return None
    if not allowed or store is None:
        return "Open Igris locally to use your private tasks and notes."
    action = match["action"].lower()
    body = match["body"].strip()
    pair = _PAIR.fullmatch(body.rstrip(".!")) if action.endswith("timer") else None
    task_title = ""
    if pair:
        task_title = (pair["direct"] or pair["suffix"]).strip()
        body = pair["duration"].strip()
        if (
            not task_title
            or len(task_title) > 500
            or _MULTIPLE.search(task_title)
            or re.search(
                r"\b(?:tomorrow|today|at \d|due|every|send|delete|invite|cancel|"
                r"email|share|run|execute|remind|schedule|then)\b|[?;\n]",
                task_title,
                re.I,
            )
        ):
            return "Give the timer and a single unscheduled task. Nothing was changed."
    if match["length"]:
        if body:
            return "Please give one timer duration. Nothing was changed."
        body = match["length"]
    if _MULTIPLE.search(body) or body.endswith("?"):
        return "Please give one clear command at a time. Nothing was changed."
    try:
        if action in {"save note", "open note"}:
            if action == "save note":
                title, _, content = body.partition(":")
                if not title.strip() or not content.strip() or len(title) > 140:
                    return "Use “save note Title: text” to create a private note."
                if not store.create_note(title.strip(), content.strip()):
                    return "That note already exists. Choose a new title."
                return f"Saved local note “{title.strip()}”."
            return store.read_note(body) or "No local note matches that exact title."
        if action.endswith("tasks"):
            if body:
                return "Use “show my tasks” to list active local tasks."
            tasks = store.list_active()
            return (
                "\n".join(f"- {task['title']}" for task in tasks) or "No active tasks."
            )
        if action == "reschedule task":
            parts = re.split(r"\s+to\s+(?=\S+(?:\s+\S+){0,4}$)", body, flags=re.I)
            title, when = (
                (" to ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ("", "")
            )
            matches = [
                t
                for t in store.list_active()
                if t["title"].casefold() == title.strip().casefold()
            ]
            if len(matches) != 1 or not when:
                return "Try “reschedule task Lab to tomorrow 9 am”."
            task = matches[0]
            if task["remind_daily_at"]:
                return "Edit this recurring reminder in Tasks to choose its schedule."
            updated = store.update_task(task["id"], due_at=when, remind_at=when)
            if not updated:
                return "The task changed. Check your task list and try again."
            return f"Rescheduled {updated['title']} for {updated['remind_at_ist']}."
        if action.endswith("timer"):
            duration = _DURATION.fullmatch(body.rstrip(".!"))
            if not duration:
                return "Give a duration, for example “set timer for 10 minutes”."
            count = _COUNTS.get(duration[1].lower()) or int(duration[1])
            seconds = count * {"s": 1, "m": 60, "h": 3600}[duration[2][0].lower()]
            if seconds > 86400:
                return "Choose a timer up to 24 hours or schedule a reminder."
            end = datetime.now(timezone.utc) + timedelta(seconds=seconds)
            timer_title = f"Timer · {count} {duration[2]}"
            if task_title:
                timer = store.add_timer_with_task(
                    timer_title, end, task_title, request_id
                )
                return (
                    f"Timer set until {timer['remind_at_ist']}. "
                    f"Added “{task_title}” to your local tasks."
                )
            task = store.add_task(
                timer_title,
                remind_at=end.isoformat(),
                request_id=request_id,
            )
            return f"Timer set. Ends at {task['remind_at_ist']}."
        if not body or len(body) > 500:
            return "Give a task title of 1–500 characters."
        if re.search(
            r"\b(?:tomorrow|today|at \d|due|every|in \d+ (?:min|hour)|"
            r"on (?:mon|tue|wed|thu|fri|sat|sun))",
            body,
            re.I,
        ):
            return None  # Let the full scheduling path resolve dates.
        task = store.add_task(body, request_id=request_id)
        return f"Added “{task['title']}” to your local tasks."
    except ValueError as exc:
        return str(exc)
    except sqlite3.Error:
        return "I couldn’t verify the local change. Check your list before retrying."


def run_quick_action(
    text: str, store: TaskStore | None, allowed: bool, request_id: str = ""
) -> dict[str, Any] | None:
    reply = quick_action(text, store, allowed, request_id)
    if reply is None:
        return None
    return {"handled": True, "intent": "quick_action", "reply": reply}
