"""When a follow-up is due, and when to check in about it, on the person's own clock."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, Self
from zoneinfo import ZoneInfo

from app.schemas.user import WorkingHours

SnoozeUntil = Literal["later", "tomorrow", "next_week"]

# How long before a set time, unless less than twice that is left when they say it.
AHEAD = timedelta(hours=2)
# What has no date is asked about once, after this.
UNDATED_AFTER = timedelta(days=3)
LATER = timedelta(hours=3)
# A date further off than this is a misreading, not a plan.
FURTHEST = timedelta(days=730)

_USUAL = WorkingHours(days=[1, 2, 3, 4, 5], start="09:00", end="17:00")


@dataclass(frozen=True)
class Due:
    at: datetime
    is_all_day: bool


@dataclass(frozen=True)
class PersonClock:
    """Where a person is and when they work: 9 to 5 on weekdays until their profile says."""

    zone: ZoneInfo
    days: tuple[int, ...]
    start: time
    end: time

    @classmethod
    def of(cls, time_zone: str | None, working_hours: dict[str, Any] | None) -> Self:
        hours = _USUAL if working_hours is None else WorkingHours.model_validate(working_hours)
        return cls(
            zone=ZoneInfo(time_zone or "UTC"),
            days=tuple(hours.days),
            start=time.fromisoformat(hours.start),
            end=time.fromisoformat(hours.end),
        )

    def local(self, at: datetime) -> datetime:
        return at.astimezone(self.zone)

    def _on(self, day: date, at: time) -> datetime:
        return datetime.combine(day, at, tzinfo=self.zone).astimezone(UTC)

    def _working_day(self, day: date, *, step: int = 1) -> date:
        """That day, or the nearest one they work after it - before it, with a `step` of -1."""
        while day.isoweekday() not in self.days:
            day += timedelta(days=step)
        return day

    def due(self, text: str | None, *, said: datetime) -> Due | None:
        """The moment a model read as `2027-01-08` or `2027-01-08T17:00`, on their clock.

        `None` for no date, for one that cannot be read, and for one that is not ahead
        of when they said it: a wrong date is worse than none.
        """
        if text is None:
            return None
        try:
            is_all_day = len(text) == len("2027-01-08")
            if is_all_day:
                day = date.fromisoformat(text)
                at = self._on(day, self.end)
                # "Tonight", said after hours.
                if at <= said and day == self.local(said).date():
                    at = self._on(day, time(23, 59))
            else:
                read = datetime.fromisoformat(text)
                at = (read if read.tzinfo else read.replace(tzinfo=self.zone)).astimezone(UTC)
        except ValueError, OverflowError:
            return None
        return Due(at, is_all_day) if said < at <= said + FURTHEST else None

    def check_in_at(self, due: Due | None, *, said: datetime) -> datetime:
        """When to ask about it: before it is due, and at an hour they are likely to read it."""
        if due is None:
            return self._on(self._working_day(self.local(said + UNDATED_AFTER).date()), self.start)
        day = self.local(due.at).date()
        if due.is_all_day:
            at = self._on(day, self.start)
        else:
            at = due.at - AHEAD
            if at < self._on(day, self.start):
                # Due first thing: the working afternoon before, rather than before they are up.
                before = self._working_day(day - timedelta(days=1), step=-1)
                at = min(at, self._on(before, self.end) - AHEAD)
        # Said too close to it for that: halfway through what was left.
        return at if at > said else said + (due.at - said) / 2

    def snoozed(self, until: SnoozeUntil, *, now: datetime) -> datetime:
        if until == "later":
            return now + LATER
        today = self.local(now).date()
        if until == "tomorrow":
            return self._on(today + timedelta(days=1), self.start)
        monday = today + timedelta(days=8 - today.isoweekday())
        return self._on(self._working_day(monday), self.start)

    def day(self, at: datetime, *, now: datetime) -> str:
        """`today`, `on Friday, Jan 8` - as a message puts it."""
        day, today = self.local(at), self.local(now).date()
        near = {-1: "yesterday", 0: "today", 1: "tomorrow"}
        return near.get((day.date() - today).days, f"on {day:%A}, {day:%b} {day.day}")

    def says(self, due: Due, *, now: datetime) -> str:
        """`due today at 5:00 PM`, `was due yesterday`."""
        at = self.local(due.at)
        clock = "" if due.is_all_day else f" at {at.hour % 12 or 12}:{at:%M} {at:%p}"
        return f"{'due' if due.at > now else 'was due'} {self.day(due.at, now=now)}{clock}"
