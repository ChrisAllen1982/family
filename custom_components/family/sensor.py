"""Sensor exposing a person's family relationships."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_CHILDREN, CONF_PERSON, CONF_PETS


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the family sensor."""
    async_add_entities([FamilySensor(entry)])


class FamilySensor(SensorEntity):
    """Expose the configured person, children and pets."""

    _attr_should_poll = False
    _attr_icon = "mdi:account-group"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the family sensor."""
        children = list(entry.options.get(CONF_CHILDREN, []))
        pets = list(entry.options.get(CONF_PETS, []))
        self._attr_unique_id = entry.entry_id
        self._attr_name = f"{entry.title} Family"
        self._attr_native_value = len(children) + len(pets)
        self._attr_extra_state_attributes = {
            CONF_PERSON: entry.data[CONF_PERSON],
            CONF_CHILDREN: children,
            CONF_PETS: pets,
        }
