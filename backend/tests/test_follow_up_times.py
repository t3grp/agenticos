"""When a follow-up is due and asked about, on the clock of somebody in Singapore."""

from datetime import UTC, datetime, timedelta

import pytest

from app.services.follow_up_times import Due, PersonClock

HOURS = {"days": [1, 2, 3, 4, 5], "start": "09:00", "end": "18:00"}
CLOCK = PersonClock.of("Asia/Singapore", HOURS)


def at(text: str) -> datetime:
    """A moment written on their clock."""
    return datetime.fromisoformat(f"{text}+08:00").astimezone(UTC)


# A Tuesday.
SAID = at("2027-01-05T14:00")


@pytest.mark.parametrize(
    ("text", "due"),
    [
        ("2027-01-08T17:00", Due(at("2027-01-08T17:00"), False)),
        ("2027-01-08T09:00:00+00:00", Due(at("2027-01-08T17:00"), False)),
        ("2027-01-08", Due(at("2027-01-08T18:00"), True)),
        (None, None),
        ("next week", None),
        ("2027-02-30", None),
        ("0001-01-01T00:00", None),
        ("2027-01-05T13:00", None),
        ("2027-01-04", None),
        ("2099-01-01", None),
    ],
)
def test_a_date_is_read_on_their_clock_or_not_at_all(text: str | None, due: Due | None) -> None:
    assert CLOCK.due(text, said=SAID) == due


def test_today_said_after_work_means_tonight() -> None:
    assert CLOCK.due("2027-01-05", said=at("2027-01-05T20:00")) == Due(at("2027-01-05T23:59"), True)


@pytest.mark.parametrize(
    ("due", "check_in"),
    [
        (Due(at("2027-01-08T17:00"), False), "2027-01-08T15:00"),
        (Due(at("2027-01-08T18:00"), True), "2027-01-08T09:00"),
        # First thing on Thursday, then on Monday: the working afternoon before.
        (Due(at("2027-01-07T09:30"), False), "2027-01-06T16:00"),
        (Due(at("2027-01-11T09:30"), False), "2027-01-08T16:00"),
        # Too close for that: halfway through what is left.
        (Due(at("2027-01-05T15:00"), False), "2027-01-05T14:30"),
        (Due(at("2027-01-05T18:00"), True), "2027-01-05T16:00"),
        # No date: once, three days on.
        (None, "2027-01-08T09:00"),
    ],
)
def test_it_checks_in_before_it_is_due(due: Due | None, check_in: str) -> None:
    assert CLOCK.check_in_at(due, said=SAID) == at(check_in)


def test_an_undated_one_waits_for_a_working_day() -> None:
    assert CLOCK.check_in_at(None, said=at("2027-01-06T14:00")) == at("2027-01-11T09:00")


def test_snoozing_starts_their_next_day_or_week() -> None:
    assert CLOCK.snoozed("later", now=SAID) == SAID + timedelta(hours=3)
    assert CLOCK.snoozed("tomorrow", now=SAID) == at("2027-01-06T09:00")
    assert CLOCK.snoozed("next_week", now=SAID) == at("2027-01-11T09:00")
    # Asked on a Sunday evening, next week is the day after.
    assert CLOCK.snoozed("next_week", now=at("2027-01-10T20:00")) == at("2027-01-11T09:00")


@pytest.mark.parametrize(
    ("due", "says"),
    [
        (Due(at("2027-01-05T17:00"), False), "due today at 5:00 PM"),
        (Due(at("2027-01-06T00:15"), False), "due tomorrow at 12:15 AM"),
        (Due(at("2027-01-08T18:00"), True), "due on Friday, Jan 8"),
        (Due(at("2027-01-04T18:00"), True), "was due yesterday"),
    ],
)
def test_it_says_when_in_words(due: Due, says: str) -> None:
    assert CLOCK.says(due, now=SAID) == says


def test_without_a_profile_it_is_nine_to_five_in_utc() -> None:
    clock = PersonClock.of(None, None)
    said = datetime(2027, 1, 5, 6, tzinfo=UTC)
    assert clock.due("2027-01-08", said=said) == Due(datetime(2027, 1, 8, 17, tzinfo=UTC), True)
