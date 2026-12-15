"""Actions for looking up family relationships."""

from collections import defaultdict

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

from .const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN

LOOKUP_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person")})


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
            if entry.state is not ConfigEntryState.LOADED:
                continue
            person = entry.data[CONF_PERSON]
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
