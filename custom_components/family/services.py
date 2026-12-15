"""Actions for looking up family relationships."""

from collections import defaultdict
import logging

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
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)

LOOKUP_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person")})
_LOGGER = logging.getLogger(__name__)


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
