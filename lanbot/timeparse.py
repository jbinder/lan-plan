"""Parse the start and end of a time box, entered in the server's time zone."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .service import UserError

_FORMATS = ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M")
_SHORT = re.compile(r"^(\d{1,2})\.(\d{1,2})\.?\s+(\d{1,2}):(\d{2})$")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")

START_HELP = "Use `2026-12-27 14:00`, `27.12.2026 14:00` or `27.12. 14:00`."
# Dates further away than this are typos (or attempts to make the bot do silly
# amounts of work); they also keep timestamps far from overflowing.
MAX_DISTANCE = timedelta(days=3 * 366)


def _near(moment: datetime, reference: datetime, text: str) -> datetime:
    if abs(moment - reference) > MAX_DISTANCE:
        raise UserError(f"{text!r} is too far away. Times must be within three years.")
    return moment


def parse_start(text: str, tz: ZoneInfo, now: datetime) -> datetime:
    """Parse a date and time. `27.12. 14:00` means the next such date from now."""
    text = " ".join(text.split())
    for fmt in _FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
        return _near(parsed, now, text)
    match = _SHORT.match(text)
    if match:
        day, month, hour, minute = (int(g) for g in match.groups())
        local_now = now.astimezone(tz)
        for year in (local_now.year, local_now.year + 1):
            try:
                candidate = datetime(year, month, day, hour, minute, tzinfo=tz)
            except ValueError:
                break
            if candidate >= local_now - timedelta(days=1):
                return candidate
    raise UserError(f"I couldn't read the start time {text!r}. {START_HELP}")


def parse_end(text: str, start: datetime) -> datetime:
    """Parse the end as `HH:MM` (the next day if it is not after the start) or a full date.

    `24:00` means midnight at the end of the start's day.
    """
    text = " ".join(text.split())
    match = _TIME.match(text)
    if match:
        hour, minute = (int(g) for g in match.groups())
        if (hour, minute) == (24, 0):
            midnight = datetime.combine(start.date(), time(0, 0), tzinfo=start.tzinfo)
            return midnight + timedelta(days=1)
        try:
            end_time = time(hour, minute)
        except ValueError as exc:
            raise UserError(f"{text!r} is not a valid time.") from exc
        end = datetime.combine(start.date(), end_time, tzinfo=start.tzinfo)
        if end <= start:
            end += timedelta(days=1)
        return end
    for fmt in _FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).replace(tzinfo=start.tzinfo)
        except ValueError:
            continue
        return _near(parsed, start, text)
    raise UserError(f"I couldn't read the end time {text!r}. Use `17:00` or a full date and time.")
