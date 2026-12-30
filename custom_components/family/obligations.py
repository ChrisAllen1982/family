"""In-memory obligation calendars for configured family members."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_CALENDARS, CONF_PERSON, DATA_MEMBERS, DOMAIN

ObligationType = Literal["hard", "soft"]


def configured_obligation_members(
    hass: HomeAssistant, *, active_only: bool = True
) -> set[str]:
    """Return members with at least one configured calendar."""
    active_entries = hass.data[DOMAIN][DATA_MEMBERS]
    return {
        entry.data[CONF_PERSON]
        for entry in hass.config_entries.async_entries(DOMAIN)
        if (not active_only or entry.entry_id in active_entries)
        and entry.data.get(CONF_PERSON)
        and entry.options.get(CONF_CALENDARS)
    }


@dataclass(frozen=True)
class TimedObligation:
    """An obligation with an explicit start and end."""

    start: datetime
    end: datetime
    summary: str
    obligation_type: ObligationType = "hard"
    additional_data: dict[str, Any] = field(default_factory=dict)
    uid: str = field(default_factory=lambda: str(uuid4()))


def obligation_uid(member: str, day: date, obligation: Any) -> str:
    """Return the calendar event UID for an obligation."""
    if isinstance(obligation, TimedObligation):
        return obligation.uid
    return f"{member}:{day.isoformat()}:{str(obligation)}"


def obligation_interval(
    day: date, obligation: Any
) -> tuple[date | datetime, date | datetime]:
    """Return a timed obligation's interval or an all-day legacy interval."""
    if isinstance(obligation, TimedObligation):
        return obligation.start, obligation.end
    return day, day + timedelta(days=1)


def _as_date(value: date | datetime | str) -> date:
    """Normalize a date, datetime, or ISO date string to a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as err:
            raise ValueError(f"Invalid obligation date: {value}") from err
    raise TypeError("Obligation dates must be dates, datetimes, or ISO date strings")


class ObligationsCalendar:
    """Store obligations by date for one family member."""

    def __init__(self) -> None:
        self._obligations: dict[date, list[Any]] = {}

    def add(self, obligation_date: date | datetime | str, obligation: Any) -> None:
        """Add an obligation on one date."""
        day = _as_date(obligation_date)
        self._obligations.setdefault(day, []).append(obligation)

    def add_obligation(
        self,
        start: datetime,
        end: datetime,
        obligation: str,
        obligation_type: ObligationType = "hard",
        additional_data: dict[str, Any] | None = None,
    ) -> None:
        """Add a timed obligation, indexed by its local start date."""
        if obligation_type not in ("hard", "soft"):
            raise ValueError(f"Invalid obligation type: {obligation_type}")
        start = dt_util.as_local(start)
        end = dt_util.as_local(end)
        if dt_util.as_utc(end) <= dt_util.as_utc(start):
            raise ValueError("The end time must be after the start time")
        self.add(
            start.date(),
            TimedObligation(
                start, end, obligation, obligation_type, deepcopy(additional_data or {})
            ),
        )

    def clear(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> int:
        """Clear all obligations between two dates, including both endpoints."""
        first = _as_date(start_date)
        last = _as_date(end_date)
        if last < first:
            raise ValueError("The end date must not be before the start date")

        removed = 0
        for day in list(self._obligations):
            if first <= day <= last:
                removed += len(self._obligations.pop(day))
        return removed

    def clear_obligations(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> int:
        """Clear all obligations between two dates, including both endpoints."""
        return self.clear(start_date, end_date)

    def get(
        self,
        first_date: date | datetime | str | None = None,
        last_date: date | datetime | str | None = None,
    ) -> dict[date, list[Any]]:
        """Return obligations, optionally restricted to an inclusive date range."""
        if first_date is None and last_date is None:
            return {day: list(obligations) for day, obligations in sorted(self._obligations.items())}
        if first_date is None or last_date is None:
            raise ValueError("Both first_date and last_date are required")
        first = _as_date(first_date)
        last = _as_date(last_date)
        if last < first:
            raise ValueError("The end date must not be before the start date")
        return {
            day: list(obligations)
            for day, obligations in sorted(self._obligations.items())
            if first <= day <= last
        }
