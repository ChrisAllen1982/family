"""Configuration flow for family relationships."""

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN

PERSON_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="person")
)
PEOPLE_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="person", multiple=True)
)


def _schema(include_person: bool) -> vol.Schema:
    """Build the relationship form."""
    fields = {}
    if include_person:
        fields[vol.Required(CONF_PERSON)] = PERSON_SELECTOR
    fields[vol.Optional(CONF_CHILDREN)] = PEOPLE_SELECTOR
    fields[vol.Optional(CONF_PETS)] = PEOPLE_SELECTOR
    return vol.Schema(fields)


def _validate(
    hass: HomeAssistant, person: str, values: dict[str, Any]
) -> dict[str, str]:
    """Validate the selected person entities and relationships."""
    for field in (CONF_PERSON, CONF_CHILDREN, CONF_PETS):
        if field == CONF_PERSON and field not in values:
            continue
        people = [person] if field == CONF_PERSON else values.get(field, [])
        if any(
            not entity_id.startswith("person.") or hass.states.get(entity_id) is None
            for entity_id in people
        ):
            return {field: "invalid_person"}
    for field in (CONF_CHILDREN, CONF_PETS):
        if person in values.get(field, []):
            return {field: "self_reference"}
    return {}


class FamilyConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create one family configuration for each person."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Select a person and their family."""
        errors = {}
        if user_input is not None:
            person = user_input[CONF_PERSON]
            errors = _validate(self.hass, person, user_input)
            if not errors:
                await self.async_set_unique_id(person)
                self._abort_if_unique_id_configured()
                state = self.hass.states.get(person)
                assert state is not None
                return self.async_create_entry(
                    title=state.name,
                    data={CONF_PERSON: person},
                    options={
                        CONF_CHILDREN: user_input.get(CONF_CHILDREN, []),
                        CONF_PETS: user_input.get(CONF_PETS, []),
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_schema(True), user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> "FamilyOptionsFlow":
        """Return the relationship editor."""
        return FamilyOptionsFlow()


class FamilyOptionsFlow(config_entries.OptionsFlowWithReload):
    """Edit a person's family relationships."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Update children and pets."""
        errors = {}
        if user_input is not None:
            errors = _validate(
                self.hass, self.config_entry.data[CONF_PERSON], user_input
            )
            if not errors:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_CHILDREN: user_input.get(CONF_CHILDREN, []),
                        CONF_PETS: user_input.get(CONF_PETS, []),
                    },
                )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _schema(False),
                user_input if user_input is not None else self.config_entry.options,
            ),
            errors=errors,
        )
