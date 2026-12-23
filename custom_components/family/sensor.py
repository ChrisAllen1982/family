"""Sensors for the next obligations of each family member."""

import asyncio
from datetime import datetime
from typing import Literal

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .const import (
    CONF_PERSON,
    DATA_OBLIGATIONS,
    DOMAIN,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .family import member_device_info
from .obligations import TimedObligation, configured_obligation_members

UNIQUE_ID_PREFIX = "next_obligation:"
SensorKind = Literal["hard", "all"]
SENSOR_KINDS: tuple[SensorKind, ...] = ("hard", "all")


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up obligation sensors for members with configured calendars."""
    manager = ObligationSensorManager(
        hass, entry, entity_platform.async_get_current_platform()
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MEMBERS_UPDATED, manager.schedule_update)
    )
    await manager.async_update()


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
