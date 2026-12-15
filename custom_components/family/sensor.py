"""Sensor exposing a person's family relationships."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_CHILDREN, CONF_PERSON, CONF_PETS


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the family relationship sensor."""
    async_add_entities([FamilySensor(entry)])


class FamilySensor(SensorEntity):
    """Expose the configured person, children and pets."""

    _attr_should_poll = False
    _attr_icon = "mdi:account-group"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the family sensor."""
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_name = f"{entry.title} Family"
        self._update_relationships()

    async def async_added_to_hass(self) -> None:
        """Listen for relationship changes."""
        await super().async_added_to_hass()
        self.async_on_remove(self._entry.add_update_listener(self._async_entry_updated))

    async def _async_entry_updated(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Update the sensor after relationships change."""
        self._update_relationships()
        self.async_write_ha_state()

    def _update_relationships(self) -> None:
        entry = self._entry
        children = list(entry.options.get(CONF_CHILDREN, []))
        pets = list(entry.options.get(CONF_PETS, []))
        self._attr_native_value = len(children) + len(pets)
        self._attr_extra_state_attributes = {
            CONF_PERSON: entry.data[CONF_PERSON],
            CONF_CHILDREN: children,
            CONF_PETS: pets,
        }
