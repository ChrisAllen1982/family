"""Calendar entities for family member obligations."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_FRIENDLY_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_platform
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.util import dt as dt_util

from .const import (
    DATA_MEMBERS,
    DATA_OBLIGATIONS,
    DOMAIN,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .obligations import ObligationsCalendar, TimedObligation

UNIQUE_ID_PREFIX = "obligations:"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up an obligations calendar for each family member."""
    manager = ObligationsCalendarManager(
        hass, entry, entity_platform.async_get_current_platform()
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MEMBERS_UPDATED, manager.schedule_update)
    )
    await manager.async_update()


class ObligationsCalendarManager:
    """Keep obligations calendar entities synchronized with family members."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        platform: EntityPlatform,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.platform = platform
        self._members: set[str] = set()
        self._lock = asyncio.Lock()

    @callback
    def schedule_update(self) -> None:
        """Schedule calendar reconciliation after membership changes."""
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update family obligation calendars"
        )

    async def async_update(self) -> None:
        """Add and remove obligation calendar entities."""
        async with self._lock:
            members: set[str] = set()
            for entry_members in self.hass.data[DOMAIN][DATA_MEMBERS].values():
                members.update(entry_members)

            calendars = self.hass.data[DOMAIN][DATA_OBLIGATIONS]
            for member in members - calendars.keys():
                calendars[member] = ObligationsCalendar()
            for member in calendars.keys() - members:
                calendars.pop(member, None)

            new_members = members - self._members
            if new_members:
                await self.platform.async_add_entities(
                    [
                        FamilyObligationsCalendar(
                            self.hass,
                            member,
                        )
                        for member in sorted(new_members)
                    ]
                )

            removed_members = self._members - members
            for member in removed_members:
                entity = self.platform.entities.get(
                    f"calendar.{member.split('.', 1)[1]}_obligations"
                )
                if entity is not None:
                    await entity.async_remove(force_remove=True)

            self._members = members


class FamilyObligationsCalendar(CalendarEntity):
    """Expose one family member's obligations as Home Assistant calendar events."""

    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, member: str) -> None:
        self.hass = hass
        self._member = member
        suffix = member.split(".", 1)[1]
        state = hass.states.get(member)
        name = (
            state.attributes.get(ATTR_FRIENDLY_NAME)
            if state and state.attributes.get(ATTR_FRIENDLY_NAME)
            else suffix.replace("_", " ").title()
        )
        self._attr_name = f"{name} obligations"
        self._attr_unique_id = f"{UNIQUE_ID_PREFIX}{member}"
        self.entity_id = f"calendar.{suffix}_obligations"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_OBLIGATIONS_UPDATED,
                self._obligations_changed,
            )
        )

    @callback
    def _obligations_changed(self) -> None:
        self.async_write_ha_state()

    def _events(self) -> list[tuple[date, Any]]:
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(self._member)
        if calendar is None:
            return []
        return [
            (day, obligation)
            for day, obligations in calendar.get().items()
            for obligation in obligations
        ]

    def _event(self, day: date, obligation: Any) -> CalendarEvent:
        if isinstance(obligation, TimedObligation):
            return CalendarEvent(
                start=obligation.start,
                end=obligation.end,
                summary=obligation.summary,
                uid=f"{self._member}:{obligation.start.isoformat()}:{obligation.summary}",
            )
        return CalendarEvent(
            start=day,
            end=day + timedelta(days=1),
            summary=str(obligation),
            uid=f"{self._member}:{day.isoformat()}:{str(obligation)}",
        )

    @property
    def event(self) -> CalendarEvent | None:
        """Return the next current or upcoming obligation."""
        now = dt_util.utcnow()
        upcoming = [
            event
            for day, obligation in self._events()
            if _as_utc((event := self._event(day, obligation)).end) > now
        ]
        if not upcoming:
            return None
        return min(upcoming, key=lambda event: _as_utc(event.start))

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Return obligation events overlapping the requested range."""
        events = []
        range_start = dt_util.as_utc(start_date)
        range_end = dt_util.as_utc(end_date)
        for day, obligation in self._events():
            event = self._event(day, obligation)
            if _as_utc(event.start) < range_end and _as_utc(event.end) > range_start:
                events.append(event)
        return sorted(events, key=lambda event: _as_utc(event.start))


def _as_utc(value: date | datetime) -> datetime:
    """Convert event dates and datetimes to UTC for interval comparisons."""
    if isinstance(value, datetime):
        return dt_util.as_utc(dt_util.as_local(value))
    return dt_util.as_utc(dt_util.as_local(datetime.combine(value, datetime.min.time())))
