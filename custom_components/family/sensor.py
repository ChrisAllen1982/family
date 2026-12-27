"""Sensors for family members' obligations and schedules."""

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Literal

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CALENDARS,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DATA_OBLIGATIONS,
    DATA_RESIDENCE,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
    SIGNAL_RESIDENCE_UPDATED,
)
from .family import member_device_info
from .groups import non_pets, resident_default
from .obligations import TimedObligation, configured_obligation_members
from .services import _event_time, async_calendar_events

UNIQUE_ID_PREFIX = "next_obligation:"
SCHEDULED_HOME_PREFIX = "scheduled_home:"
SensorKind = Literal["hard", "all"]
SENSOR_KINDS: tuple[SensorKind, ...] = ("hard", "all")
REFRESH_INTERVAL = timedelta(minutes=5)
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up member sensors or the shared scheduled-home sensor."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        async_add_entities([FamilyScheduledHomeSensor(hass)])
        return
    manager = ObligationSensorManager(
        hass, entry, entity_platform.async_get_current_platform()
    )
    scheduled_home = ScheduledHomeManager(
        hass, entry, entity_platform.async_get_current_platform()
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MEMBERS_UPDATED, manager.schedule_update)
    )
    for signal in (SIGNAL_MEMBERS_UPDATED, SIGNAL_RESIDENCE_UPDATED):
        entry.async_on_unload(
            async_dispatcher_connect(hass, signal, scheduled_home.schedule_update)
        )
    await manager.async_update()
    await scheduled_home.async_update()


class FamilyScheduledHomeSensor(SensorEntity):
    """Show whether any resident is scheduled to be home."""

    _attr_should_poll = False
    _attr_name = "Family scheduled home"
    _attr_unique_id = "family_scheduled_home"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.entity_id = "sensor.family_scheduled_home"
        self._unsub_sensors = None
        self._sensor_ids: dict[str, str | None] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        for signal in (SIGNAL_MEMBERS_UPDATED, SIGNAL_RESIDENCE_UPDATED):
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal, self._update_members)
            )
        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed
            )
        )
        self.async_on_remove(self._unsubscribe_sensors)
        self._update_members()

    @callback
    def _unsubscribe_sensors(self) -> None:
        if self._unsub_sensors:
            self._unsub_sensors()
            self._unsub_sensors = None

    @callback
    def _registry_changed(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        registered = er.async_get(self.hass).async_get(entity_id)
        if entity_id in self._sensor_ids.values() or (
            registered is not None
            and registered.domain == "sensor"
            and registered.platform == DOMAIN
            and registered.unique_id.startswith(SCHEDULED_HOME_PREFIX)
        ):
            self._update_members()

    @callback
    def _update_members(self) -> None:
        residence = self.hass.data[DOMAIN][DATA_RESIDENCE]
        registry = er.async_get(self.hass)
        self._sensor_ids = {
            member: registry.async_get_entity_id(
                "sensor", DOMAIN, f"{SCHEDULED_HOME_PREFIX}{member}"
            )
            for member in non_pets(self.hass)
            if residence.get(member, resident_default(self.hass, member))
        }
        self._unsubscribe_sensors()
        entity_ids = {entity_id for entity_id in self._sensor_ids.values() if entity_id}
        if entity_ids:
            self._unsub_sensors = async_track_state_change_event(
                self.hass, entity_ids, self._sensor_changed
            )
        self._update_state()

    @callback
    def _sensor_changed(self, _event: Event) -> None:
        self._update_state()

    @callback
    def _update_state(self) -> None:
        states = [
            self.hass.states.get(entity_id) if entity_id else None
            for entity_id in self._sensor_ids.values()
        ]
        any_home = any(state is not None and state.state == "true" for state in states)
        self._attr_available = any_home or all(
            state is not None and state.state == "false" for state in states
        )
        self._attr_native_value = "true" if any_home else "false"
        self.async_write_ha_state()


class ScheduledHomeManager:
    """Keep the scheduled-home sensor in sync with residence."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, platform: EntityPlatform
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.platform = platform
        self._active = False
        self._lock = asyncio.Lock()

    @callback
    def schedule_update(self) -> None:
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update scheduled home sensor"
        )

    async def async_update(self) -> None:
        async with self._lock:
            member = self.entry.data[CONF_PERSON]
            eligible = member in non_pets(self.hass)
            active = eligible and self.hass.data[DOMAIN][DATA_RESIDENCE].get(
                member, False
            )
            registry = er.async_get(self.hass)
            entity_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{SCHEDULED_HOME_PREFIX}{member}"
            )
            if not active and entity_id:
                entity = self.platform.entities.get(entity_id)
                if not eligible:
                    registry.async_remove(entity_id)
                if entity is not None:
                    await entity.async_remove(force_remove=True)
            if active and not self._active:
                await self.platform.async_add_entities(
                    [ScheduledHomeSensor(self.hass, self.entry, member)]
                )
            self._active = active


class ScheduledHomeSensor(SensorEntity):
    """Determine whether a resident's current events indicate they are home."""

    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, member: str) -> None:
        self.hass = hass
        self._entry = entry
        self._member = member
        self._lock = asyncio.Lock()
        self._unsub_timer = None
        self._unsub_calendars = None
        self._removed = False
        self._generation = 0
        suffix = member.split(".", 1)[1]
        person = hass.states.get(member)
        name = person.name if person else suffix.replace("_", " ").title()
        self._attr_name = f"{name} scheduled home"
        self._attr_unique_id = f"{SCHEDULED_HOME_PREFIX}{member}"
        self._attr_device_info = member_device_info(hass, member)
        self._attr_available = False
        self.entity_id = f"sensor.{suffix}_scheduled_home"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._removed = False
        for signal in (SIGNAL_MEMBERS_UPDATED, SIGNAL_OBLIGATIONS_UPDATED):
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal, self._schedule_refresh)
            )
        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._obligations_registry_changed
            )
        )
        self.async_on_remove(self._cleanup)
        self._schedule_refresh()

    @callback
    def _obligations_registry_changed(self, event: Event) -> None:
        registered = er.async_get(self.hass).async_get(event.data["entity_id"])
        if (
            registered is not None
            and registered.domain == "calendar"
            and registered.platform == DOMAIN
            and registered.unique_id == f"obligations:{self._member}"
        ):
            self._schedule_refresh()

    @callback
    def _cleanup(self) -> None:
        self._removed = True
        self._generation += 1
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_calendars:
            self._unsub_calendars()
            self._unsub_calendars = None

    @callback
    def _schedule_refresh(self, *_args: object) -> None:
        if not self._removed:
            self.hass.async_create_task(self._async_refresh(self._generation))

    async def _async_refresh(self, generation: int) -> None:
        async with self._lock:
            if self._removed or generation != self._generation:
                return
            if self._unsub_timer:
                self._unsub_timer()
                self._unsub_timer = None
            if self._unsub_calendars:
                self._unsub_calendars()
                self._unsub_calendars = None
            calendars = set(self._entry.options.get(CONF_CALENDARS, []))
            obligations_id = None
            if calendars:
                obligations_id = er.async_get(self.hass).async_get_entity_id(
                    "calendar", DOMAIN, f"obligations:{self._member}"
                )
                if obligations_id:
                    calendars.add(obligations_id)
            if calendars:
                self._unsub_calendars = async_track_state_change_event(
                    self.hass, calendars, self._schedule_refresh
                )
            now = dt_util.utcnow()
            next_refresh = now + REFRESH_INTERVAL
            try:
                if calendars and not obligations_id:
                    raise HomeAssistantError(
                        f"Obligations calendar for {self._member} is unavailable"
                    )
                events = await async_calendar_events(
                    self.hass, calendars, now, next_refresh
                )
                if self._removed or generation != self._generation:
                    return
                active_events = []
                for event in events:
                    start = _event_time(event, "start")
                    end = _event_time(event, "end")
                    for boundary in (start, end):
                        if now < boundary < next_refresh:
                            next_refresh = boundary
                    if start <= now < end:
                        active_events.append(event)
                away = bool(active_events) and all(
                    str(event.get("location") or "").strip() for event in active_events
                )
                self._attr_native_value = "false" if away else "true"
                self._attr_extra_state_attributes = {
                    "events": active_events if away else []
                }
                self._attr_available = True
            except HomeAssistantError as err:
                if self._removed or generation != self._generation:
                    return
                _LOGGER.warning("Unable to update scheduled home for %s: %s", self._member, err)
                self._attr_available = False
                self._attr_native_value = None
                self._attr_extra_state_attributes = {"events": []}
            if not self._removed:
                self._unsub_timer = async_track_point_in_utc_time(
                    self.hass, self._schedule_refresh, next_refresh
                )
                self.async_write_ha_state()


class ObligationSensorManager:
    """Keep sensors synchronized with calendar configuration."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, platform: EntityPlatform
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.platform = platform
        self._members: set[str] = set()
        self._lock = asyncio.Lock()

    @callback
    def schedule_update(self) -> None:
        """Schedule reconciliation after membership changes."""
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update family obligation sensors"
        )

    async def async_update(self) -> None:
        """Add and remove sensors to match configured calendars."""
        async with self._lock:
            own_member = {self.entry.data[CONF_PERSON]}
            members = configured_obligation_members(self.hass) & own_member
            configured = (
                configured_obligation_members(self.hass, active_only=False) & own_member
            )
            desired_ids = {
                f"{UNIQUE_ID_PREFIX}{member}:{kind}"
                for member in members
                for kind in SENSOR_KINDS
            }
            configured_ids = {
                f"{UNIQUE_ID_PREFIX}{member}:{kind}"
                for member in configured
                for kind in SENSOR_KINDS
            }
            registry = er.async_get(self.hass)
            for registered in er.async_entries_for_config_entry(
                registry, self.entry.entry_id
            ):
                if (
                    registered.domain == "sensor"
                    and registered.platform == DOMAIN
                    and registered.unique_id.startswith(UNIQUE_ID_PREFIX)
                    and registered.unique_id not in desired_ids
                ):
                    entity = self.platform.entities.get(registered.entity_id)
                    if registered.unique_id not in configured_ids:
                        registry.async_remove(registered.entity_id)
                    if entity is not None:
                        await entity.async_remove(force_remove=True)
            if new_members := members - self._members:
                await self.platform.async_add_entities(
                    [
                        NextObligationSensor(self.hass, member, kind)
                        for member in sorted(new_members)
                        for kind in SENSOR_KINDS
                    ]
                )
            self._members = members


class NextObligationSensor(SensorEntity):
    """Expose the start of the next current or upcoming obligation."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self, hass: HomeAssistant, member: str, kind: SensorKind
    ) -> None:
        self.hass = hass
        self._member = member
        self._kind = kind
        self._unsub_timer = None
        suffix = member.split(".", 1)[1]
        person = hass.states.get(member)
        name = person.name if person else suffix.replace("_", " ").title()
        qualifier = "hard " if kind == "hard" else ""
        self._attr_name = f"{name} next {qualifier}obligation"
        self._attr_unique_id = f"{UNIQUE_ID_PREFIX}{member}:{kind}"
        self._attr_device_info = member_device_info(hass, member)
        self.entity_id = f"sensor.{suffix}_next_{qualifier.replace(' ', '_')}obligation"

    async def async_added_to_hass(self) -> None:
        """Listen for changes and schedule the next expiration."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_OBLIGATIONS_UPDATED, self._obligations_changed
            )
        )
        self.async_on_remove(self._cancel_timer)
        self._update_next()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _obligations_changed(self) -> None:
        self._update_next()
        self.async_write_ha_state()

    @callback
    def _expired(self, now: datetime) -> None:
        self._unsub_timer = None
        self._obligations_changed()

    @callback
    def _update_next(self) -> None:
        self._cancel_timer()
        now = dt_util.utcnow()
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(self._member)
        obligations = (
            (
                obligation
                for items in calendar.get().values()
                for obligation in items
                if isinstance(obligation, TimedObligation)
                and (self._kind == "all" or obligation.obligation_type == "hard")
                and dt_util.as_utc(obligation.end) > now
            )
            if calendar is not None
            and self._member in configured_obligation_members(self.hass)
            else ()
        )
        next_obligation = min(
            obligations, key=lambda obligation: dt_util.as_utc(obligation.start), default=None
        )
        self._attr_native_value = next_obligation.start if next_obligation else None
        if next_obligation is not None:
            self._unsub_timer = async_track_point_in_utc_time(
                self.hass, self._expired, dt_util.as_utc(next_obligation.end)
            )
