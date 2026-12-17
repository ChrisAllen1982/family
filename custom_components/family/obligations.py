"""In-memory obligation calendars for configured family members."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any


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
        self, obligation_date: date | datetime | str, obligation: Any
    ) -> None:
        """Add an obligation on one date."""
        self.add(obligation_date, obligation)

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
