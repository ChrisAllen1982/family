"""Family relationships for Home Assistant."""

import asyncio
import logging

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_component import EntityComponent

from .const import (
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    CONF_TOGETHER_DISTANCE,
    DATA_MEMBERS,
    DATA_OBLIGATIONS,
    DATA_RESIDENCE,
    DEFAULT_TOGETHER_DISTANCE,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
    SIGNAL_DISTANCE_UPDATED,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .groups import FamilyGroups, MemberGroups
from .notifications import async_register_person_action, async_setup_notifications
from .obligations import ObligationsCalendar, configured_obligation_members
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Family component."""
    async_setup_notifications(hass)
    hass.data[DOMAIN] = {
        CONF_TOGETHER_DISTANCE: DEFAULT_TOGETHER_DISTANCE,
        DATA_MEMBERS: {},
        DATA_OBLIGATIONS: {},
        DATA_RESIDENCE: {},
        "member_entry_lock": asyncio.Lock(),
        "member_groups": {},
        "component": EntityComponent(_LOGGER, DOMAIN, hass),
    }
    hass.data[DOMAIN]["component"].register_shutdown()
    for entry in hass.config_entries.async_entries(DOMAIN):
        _remove_legacy_scheduled_home_sensor(hass, entry)
        if entry.data.get(CONF_PERSON):
            _remove_legacy_sensor(hass, entry)
            if entry.disabled_by is None:
                _update_members(hass, entry)
    async_setup_services(hass)
    if not any(
        entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
        for entry in hass.config_entries.async_entries(DOMAIN)
    ):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_INTEGRATION_DISCOVERY}, data={}
            )
        )
    return True


@callback
def _remove_legacy_scheduled_home_sensor(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove scheduled-home entities from the former sensor platform."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        unique_id = "family_scheduled_home"
    elif person := entry.data.get(CONF_PERSON):
        unique_id = f"scheduled_home:{person}"
    else:
        return
    registry = er.async_get(hass)
    if sensor_id := registry.async_get_entity_id("sensor", DOMAIN, unique_id):
        registry.async_remove(sensor_id)


@callback
def _remove_legacy_sensor(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the obsolete relationship sensor, including for disabled entries."""
    registry = er.async_get(hass)
    sensor_id = registry.async_get_entity_id("sensor", DOMAIN, entry.entry_id)
    if sensor_id:
        registry.async_remove(sensor_id)


@callback
def _update_members(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update the family members contributed by a person entry."""
    hass.data[DOMAIN][DATA_MEMBERS][entry.entry_id] = (
        {entry.data[CONF_PERSON]}
        | set(entry.options.get(CONF_CHILDREN, []))
        | set(entry.options.get(CONF_PETS, []))
    )
    _sync_member_obligations(hass, entry.data[CONF_PERSON])
    async_dispatcher_send(hass, SIGNAL_MEMBERS_UPDATED)
    async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
    hass.async_create_task(_async_ensure_member_entries(hass))


async def _async_ensure_member_entries(hass: HomeAssistant) -> None:
    """Create entries for referenced people who do not already have one."""
    async with hass.data[DOMAIN]["member_entry_lock"]:
        members = set().union(*hass.data[DOMAIN][DATA_MEMBERS].values())
        configured = {
            entry.data.get(CONF_PERSON)
            for entry in hass.config_entries.async_entries(DOMAIN)
        }
        for person in sorted(members - configured):
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={CONF_PERSON: person},
            )
            if result["type"] is not FlowResultType.CREATE_ENTRY and not (
                result["type"] is FlowResultType.ABORT
                and result.get("reason") == "already_configured"
            ):
                _LOGGER.warning(
                    "Could not automatically create Family entry for %s: %s",
                    person,
                    result,
                )


@callback
def _migrate_member_registry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Move existing member entities and their device to the person's entry."""
    member = entry.data[CONF_PERSON]
    registry = er.async_get(hass)
    for domain, unique_id in (
        (DOMAIN, f"member:{member}"),
        ("switch", f"resident:{member}"),
        ("calendar", f"obligations:{member}"),
        ("sensor", f"next_obligation:{member}:all"),
        ("sensor", f"next_obligation:{member}:hard"),
    ):
        if entity_id := registry.async_get_entity_id(domain, DOMAIN, unique_id):
            registered = registry.async_get(entity_id)
            if registered and registered.config_entry_id != entry.entry_id:
                registry.async_update_entity(entity_id, config_entry_id=entry.entry_id)
    devices = dr.async_get(hass)
    device = devices.async_get_device(identifiers={(DOMAIN, member)})
    if device:
        devices.async_update_device(device.id, add_config_entry_id=entry.entry_id)
        for settings in hass.config_entries.async_entries(DOMAIN):
            if (
                settings.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
                and settings.entry_id in device.config_entries
            ):
                devices.async_update_device(
                    device.id, remove_config_entry_id=settings.entry_id
                )


@callback
def _sync_member_obligations(hass: HomeAssistant, member: str) -> None:
    """Create or discard obligation storage after a configuration change."""
    calendars = hass.data[DOMAIN][DATA_OBLIGATIONS]
    if member in configured_obligation_members(hass):
        if member not in calendars:
            calendars[member] = ObligationsCalendar()
    else:
        calendars.pop(member, None)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply a settings or relationship change."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        hass.data[DOMAIN][CONF_TOGETHER_DISTANCE] = entry.options[CONF_TOGETHER_DISTANCE]
        async_dispatcher_send(hass, SIGNAL_DISTANCE_UPDATED)
    else:
        _update_members(hass, entry)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up global settings or a person's family relationships."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        hass.data[DOMAIN][CONF_TOGETHER_DISTANCE] = entry.options[CONF_TOGETHER_DISTANCE]
        groups = FamilyGroups(hass, entry)
        await groups.async_setup()
        hass.data[DOMAIN]["groups"] = groups
        await hass.config_entries.async_forward_entry_setups(entry, ("binary_sensor",))
        entry.async_on_unload(entry.add_update_listener(_async_options_updated))
        async_dispatcher_send(hass, SIGNAL_DISTANCE_UPDATED)
        return True

    if not entry.data.get(CONF_PERSON):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="missing_configured_person",
        )
    remove_action = async_register_person_action(hass, entry)
    entry.async_on_unload(remove_action)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    _remove_legacy_sensor(hass, entry)
    _update_members(hass, entry)
    _migrate_member_registry(hass, entry)
    if not await hass.data[DOMAIN]["component"].async_setup_entry(entry):
        return False
    await hass.config_entries.async_forward_entry_setups(
        entry, ("binary_sensor", "calendar", "sensor", "switch")
    )
    groups = MemberGroups(hass, entry)
    await groups.async_setup()
    hass.data[DOMAIN]["member_groups"][entry.entry_id] = groups
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload global settings or a person's family relationships."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
        if not await hass.config_entries.async_unload_platforms(entry, ("binary_sensor",)):
            return False
        await hass.data[DOMAIN].pop("groups").async_unload()
        return True
    if not await hass.config_entries.async_unload_platforms(
        entry, ("binary_sensor", "calendar", "sensor", "switch")
    ):
        return False
    await hass.data[DOMAIN]["member_groups"].pop(entry.entry_id).async_unload()
    if not await hass.data[DOMAIN]["component"].async_unload_entry(entry):
        return False
    hass.data[DOMAIN][DATA_MEMBERS].pop(entry.entry_id, None)
    async_dispatcher_send(hass, SIGNAL_MEMBERS_UPDATED)
    async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up member data or recreate removed shared settings."""
    if person := entry.data.get(CONF_PERSON):
        _sync_member_obligations(hass, person)
        async_dispatcher_send(hass, SIGNAL_MEMBERS_UPDATED)
        async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS and any(
        existing.data.get(CONF_PERSON)
        for existing in hass.config_entries.async_entries(DOMAIN)
    ):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_INTEGRATION_DISCOVERY}, data={}
            )
        )
