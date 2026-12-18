"""Actions for looking up family relationships."""

from collections import defaultdict
import logging
from datetime import date, datetime

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    DATA_OBLIGATIONS,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
    SIGNAL_OBLIGATIONS_UPDATED,
)

LOOKUP_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person")})
_LOGGER = logging.getLogger(__name__)


def _date_value(value: str) -> date:
    """Validate and convert an ISO date used by obligation actions."""
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as err:
        raise vol.Invalid("invalid_date") from err


def _datetime_value(value: str | datetime) -> datetime:
    """Validate a date and time and interpret naive values in local time."""
    if isinstance(value, str) and "T" not in value and " " not in value:
        raise vol.Invalid("A date and time is required")
    return dt_util.as_local(cv.datetime(value))


def _valid_interval(data: dict) -> dict:
    """Require a positive duration."""
    if dt_util.as_utc(data["end"]) <= dt_util.as_utc(data["start"]):
        raise vol.Invalid("The end time must be after the start time")
    return data


OBLIGATION_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person"),
            vol.Required("start"): _datetime_value,
            vol.Required("end"): _datetime_value,
            vol.Required("obligation"): str,
            vol.Optional("obligation_type", default="hard"): vol.In(("hard", "soft")),
        }
    ),
    _valid_interval,
)

CLEAR_OBLIGATIONS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person"),
        vol.Required("start_date"): _date_value,
        vol.Required("end_date"): _date_value,
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register relationship lookup actions."""

    @callback
    def get_relationships(call: ServiceCall) -> ServiceResponse:
        """Return the requested parents or owners."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        parents: dict[str, set[str]] = defaultdict(set)
        owners: dict[str, set[str]] = defaultdict(set)
        for entry in hass.config_entries.async_entries(DOMAIN):
            if (
                entry.state is not ConfigEntryState.LOADED
                or entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
            ):
                continue
            person = entry.data.get(CONF_PERSON)
            if not person:
                _LOGGER.warning(
                    "Skipping Family entry %s because it has no configured person",
                    entry.entry_id,
                )
                continue
            for child in entry.options.get(CONF_CHILDREN, []):
                parents[child].add(person)
            for pet in entry.options.get(CONF_PETS, []):
                owners[pet].add(person)

        if call.service == "get_parents":
            return {"parents": sorted(parents[entity_id])}

        found = set(owners[entity_id])
        pending = list(found)
        while pending:
            person = pending.pop()
            for parent in parents[person] - found:
                found.add(parent)
                pending.append(parent)
        found.discard(entity_id)
        return {"owners": sorted(found)}

    for action in ("get_parents", "get_owners"):
        hass.services.async_register(
            DOMAIN,
            action,
            get_relationships,
            schema=LOOKUP_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )

    @callback
    def clear_obligations(call: ServiceCall) -> ServiceResponse:
        """Clear one member's obligations over an inclusive date range."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar = hass.data[DOMAIN][DATA_OBLIGATIONS].get(entity_id)
        if calendar is None:
            return {"cleared": 0}
        cleared = calendar.clear_obligations(
            call.data["start_date"], call.data["end_date"]
        )
        async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
        return {"cleared": cleared}

    @callback
    def add_obligation(call: ServiceCall) -> ServiceResponse:
        """Add an obligation to one family member's calendar."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar = hass.data[DOMAIN][DATA_OBLIGATIONS].get(entity_id)
        if calendar is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar.add_obligation(
            call.data["start"],
            call.data["end"],
            call.data["obligation"],
            call.data["obligation_type"],
        )
        async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
        return {"added": True}

    hass.services.async_register(
        DOMAIN,
        "clear_obligations",
        clear_obligations,
        schema=CLEAR_OBLIGATIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "add_obligation",
        add_obligation,
        schema=OBLIGATION_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
