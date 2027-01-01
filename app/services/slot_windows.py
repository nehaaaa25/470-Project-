"""Shared by #6 pickup slots and #7 drop-off slots (owner: Esha): reading the "open new time slots" form.

One form opens the same time window on every chosen weekday between two dates.
"""
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from app.models.plan import WEEKDAYS
from app.services import validation as v
from app.services.validation import ServiceError

OPEN_AHEAD_DAYS = 60  # slots can be opened this far ahead
MAX_CAPACITY = 200


class Window(NamedTuple):
    days: list[date]
    start: time
    end: time
    capacity: int


def capacity_value(value: str) -> int:
    return v.integer(value, "Capacity", min_value=1, max_value=MAX_CAPACITY)


def _time(value: str, label: str) -> time:
    try:
        return time.fromisoformat((value or "").strip()).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError:
        raise ServiceError(f"{label} must be a valid time (HH:MM).") from None


def read_window(*, first_date: str, last_date: str, days: list[str], start_time: str, end_time: str, capacity: str,
                now: datetime) -> Window:
    first = v.date_value(first_date, "First date")
    last = v.date_value(last_date, "Last date") if (last_date or "").strip() else first
    if first < now.date():
        raise ServiceError("The first date cannot be in the past.")
    if last < first:
        raise ServiceError("The last date must be on or after the first date.")
    if last > now.date() + timedelta(days=OPEN_AHEAD_DAYS):
        raise ServiceError(f"Slots can be opened at most {OPEN_AHEAD_DAYS} days ahead.")
    start, end = _time(start_time, "Start time"), _time(end_time, "End time")
    if end <= start:
        raise ServiceError("The end time must be after the start time.")
    places = capacity_value(capacity)
    weekdays = set(days or []) & set(WEEKDAYS)
    if not weekdays:
        raise ServiceError("Choose at least one weekday.")
    dates = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return Window([d for d in dates if WEEKDAYS[d.weekday()] in weekdays], start, end, places)


def overlaps(slots, day: date, start: time, end: time) -> bool:
    return any(s.slot_date == day and s.start_time < end and s.end_time > start for s in slots)
