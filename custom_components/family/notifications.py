"""Notification actions for configured family members."""

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_set_service_schema

from .const import CONF_NOTIFY_ENTITY, CONF_PERSON, DOMAIN

_LOGGER = logging.getLogger(__name__)
_NOTIFY = "notify"
_MEMBER = "member"
_MESSAGE = "message"
_TITLE = "title"
_SCHEMA = vol.Schema(
    {
        vol.Required(_MESSAGE): cv.string,
        vol.Optional(_TITLE): cv.string,
        vol.Optional(_MEMBER): cv.entity_domain("person"),
    }
)
_PERSON_SCHEMA = vol.Schema(
    {vol.Required(_MESSAGE): cv.string, vol.Optional(_TITLE): cv.string}
)


async def _async_notify(
    hass: HomeAssistant, call: ServiceCall, person: str | None
) -> None:
    """Deliver to the selected loaded entries and report any failures."""
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED and entry.data.get(CONF_PERSON)
    ]
    if person is not None:
        entries = [entry for entry in entries if entry.data[CONF_PERSON] == person]
        if not entries:
            raise ServiceValidationError(f"No loaded Family entry for {person}")
        if not entries[0].options.get(CONF_NOTIFY_ENTITY):
            raise ServiceValidationError(
                f"No notification entity configured for {person}"
            )
    entries = [entry for entry in entries if entry.options.get(CONF_NOTIFY_ENTITY)]
    if not entries:
        raise ServiceValidationError("No Family notification entities are configured")

    failed = []
    for entry in entries:
        member = entry.data[CONF_PERSON]
        entity_id = entry.options[CONF_NOTIFY_ENTITY]
        state = hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            failed.append(f"{member} ({entity_id} unavailable)")
            continue
        data = {ATTR_ENTITY_ID: entity_id, _MESSAGE: call.data[_MESSAGE]}
        if _TITLE in call.data:
            data[_TITLE] = call.data[_TITLE]
        try:
            await hass.services.async_call(
                _NOTIFY, "send_message", data, blocking=True, context=call.context
            )
        except Exception:
            _LOGGER.exception(
                "Notification delivery failed for %s via %s", member, entity_id
            )
            failed.append(f"{member} ({entity_id})")
    if failed:
        raise HomeAssistantError("Family notifications failed: " + ", ".join(failed))


@callback
def _register_description(hass: HomeAssistant, name: str, *, member: bool) -> None:
    fields = {
        _MESSAGE: {
            "name": "Message",
            "description": "The notification message.",
            "required": True,
            "selector": {"text": {"multiline": True}},
        },
        _TITLE: {
            "name": "Title",
            "description": "An optional notification title.",
            "selector": {"text": {}},
        },
    }
    if member:
        fields[_MEMBER] = {
            "name": "Family member",
            "description": (
                "A configured person; omit to notify everyone with a destination."
            ),
            "selector": {"entity": {"domain": "person"}},
        }
    async_set_service_schema(
        hass,
        _NOTIFY,
        name,
        {"name": f"Send a notification with {name}", "fields": fields},
    )


@callback
def async_setup_notifications(hass: HomeAssistant) -> None:
    """Register the family broadcast action without replacing another service."""
    if hass.services.has_service(_NOTIFY, DOMAIN):
        raise HomeAssistantError("Cannot register notify.family: action already exists")

    async def notify_family(call: ServiceCall) -> None:
        await _async_notify(hass, call, call.data.get(_MEMBER))

    hass.services.async_register(_NOTIFY, DOMAIN, notify_family, schema=_SCHEMA)
    _register_description(hass, DOMAIN, member=True)


@callback
def async_register_person_action(
    hass: HomeAssistant, entry: ConfigEntry
) -> CALLBACK_TYPE:
    """Register an individual action for a configured person."""
    person = entry.data[CONF_PERSON]
    action = f"family_{person.split('.', 1)[1]}"
    if hass.services.has_service(_NOTIFY, action):
        raise ConfigEntryError(f"Cannot register notify.{action}: action already exists")

    async def notify_person(call: ServiceCall) -> None:
        await _async_notify(hass, call, person)

    hass.services.async_register(_NOTIFY, action, notify_person, schema=_PERSON_SCHEMA)
    registered_service = hass.services.async_services_for_domain(_NOTIFY)[action]
    _register_description(hass, action, member=False)

    @callback
    def remove_action() -> None:
        if (
            hass.services.async_services_for_domain(_NOTIFY).get(action)
            is registered_service
        ):
            hass.services.async_remove(_NOTIFY, action)

    return remove_action
