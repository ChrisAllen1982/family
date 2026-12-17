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

from .const import (
    DATA_MEMBERS,
    DATA_OBLIGATIONS,
    DOMAIN,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .obligations import ObligationsCalendar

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
        return CalendarEvent(
            start=day,
            end=day + timedelta(days=1),
            summary=str(obligation),
            uid=f"{self._member}:{day.isoformat()}:{str(obligation)}",
        )

    @property
    def event(self) -> CalendarEvent | None:
        """Return the next current or upcoming obligation."""
        today = datetime.now().astimezone().date()
        upcoming = [
            (day, obligation)
            for day, obligation in self._events()
            if day >= today
        ]
        if not upcoming:
            return None
        day, obligation = sorted(upcoming, key=lambda item: item[0])[0]
        return self._event(day, obligation)

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Return obligation events overlapping the requested range."""
        range_start = start_date.date()
        range_end = end_date.date()
        events = []
        for day, obligation in self._events():
            if range_start <= day < range_end:
                events.append(self._event(day, obligation))
        return sorted(events, key=lambda event: event.start)
