"""Residence switches for family members."""

import asyncio
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONF_PERSON,
    DATA_RESIDENCE,
    DOMAIN,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_RESIDENCE_UPDATED,
)
from .family import member_device_info
from .groups import non_pets, resident_default

UNIQUE_ID_PREFIX = "resident:"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create residence switches for non-pet members."""
    manager = ResidenceManager(hass, entry, entity_platform.async_get_current_platform())
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MEMBERS_UPDATED, manager.schedule_update)
    )
    await manager.async_update()


class ResidenceManager:
    """Keep switches in sync with non-pet membership."""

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
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update residence switches"
        )

    async def async_update(self) -> None:
        async with self._lock:
            members = non_pets(self.hass) & {self.entry.data[CONF_PERSON]}
            desired = {f"{UNIQUE_ID_PREFIX}{member}" for member in members}
            registry = er.async_get(self.hass)
            for registered in er.async_entries_for_config_entry(
                registry, self.entry.entry_id
            ):
                if (
                    registered.domain == "switch"
                    and registered.platform == DOMAIN
                    and registered.unique_id.startswith(UNIQUE_ID_PREFIX)
                    and registered.unique_id not in desired
                ):
                    entity = self.platform.entities.get(registered.entity_id)
                    registry.async_remove(registered.entity_id)
                    if entity is not None:
                        await entity.async_remove(force_remove=True)
            for member in self._members - members:
                self.hass.data[DOMAIN][DATA_RESIDENCE].pop(member, None)
            if new_members := members - self._members:
                await self.platform.async_add_entities(
                    [ResidenceSwitch(self.hass, member) for member in sorted(new_members)]
                )
            for member in self._members & members:
                entity_id = registry.async_get_entity_id(
                    "switch", DOMAIN, f"{UNIQUE_ID_PREFIX}{member}"
                )
                if entity_id and isinstance(
                    entity := self.platform.entities.get(entity_id), ResidenceSwitch
                ):
                    entity.apply_default()
            self._members = members


class ResidenceSwitch(SwitchEntity, RestoreEntity):
    """Store whether a family member is currently a resident."""

    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, member: str) -> None:
        self.hass = hass
        self._member = member
        state = hass.states.get(member)
        name = state.name if state else member.split(".", 1)[1]
        self._attr_name = f"{name} resident"
        self._attr_unique_id = f"{UNIQUE_ID_PREFIX}{member}"
        self._attr_device_info = member_device_info(hass, member)
        self.entity_id = f"switch.{member.split('.', 1)[1]}_resident"
        self._attr_is_on = resident_default(hass, member)
        self._manually_changed = False

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        return {"manually_changed": self._manually_changed}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        previous = await self.async_get_last_state()
        if previous is not None and previous.state in (STATE_ON, STATE_OFF):
            self._manually_changed = previous.attributes.get("manually_changed", True)
            if self._manually_changed:
                self._attr_is_on = previous.state == STATE_ON
        self._publish()

    @callback
    def apply_default(self) -> None:
        """Apply changes to the default only until the switch is changed."""
        if not self._manually_changed:
            self._attr_is_on = resident_default(self.hass, self._member)
            self._publish()
            self.async_write_ha_state()

    @callback
    def _publish(self) -> None:
        self.hass.data[DOMAIN][DATA_RESIDENCE][self._member] = self._attr_is_on
        async_dispatcher_send(self.hass, SIGNAL_RESIDENCE_UPDATED)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._manually_changed = True
        self._attr_is_on = True
        self._publish()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._manually_changed = True
        self._attr_is_on = False
        self._publish()
        self.async_write_ha_state()
