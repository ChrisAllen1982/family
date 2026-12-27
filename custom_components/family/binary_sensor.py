"""Scheduled-home binary sensors for family members."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_ENTRY_TYPE,
    ENTRY_TYPE_SETTINGS,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_RESIDENCE_UPDATED,
)
from .sensor import FamilyScheduledHomeSensor, ScheduledHomeManager


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the family or member scheduled-home binary sensor."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        async_add_entities([FamilyScheduledHomeSensor(hass)])
        return
    manager = ScheduledHomeManager(
        hass, entry, entity_platform.async_get_current_platform()
    )
    for signal in (SIGNAL_MEMBERS_UPDATED, SIGNAL_RESIDENCE_UPDATED):
        entry.async_on_unload(
            async_dispatcher_connect(hass, signal, manager.schedule_update)
        )
    await manager.async_update()
