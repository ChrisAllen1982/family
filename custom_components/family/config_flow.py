"""Configuration flow for family relationships."""

import math
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_DATE_OF_BIRTH,
    CONF_ENTRY_TYPE,
    CONF_NOTIFY_ENTITY,
    CONF_PERSON,
    CONF_PETS,
    CONF_RESIDENT,
    CONF_TOGETHER_DISTANCE,
    DEFAULT_TOGETHER_DISTANCE,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)

PERSON_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="person")
)
PEOPLE_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="person", multiple=True)
)
CALENDARS_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="calendar", multiple=True)
)
NOTIFY_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="notify")
)
DISTANCE_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0, step="any", unit_of_measurement="m", mode=selector.NumberSelectorMode.BOX
    )
)


DISTANCE_SCHEMA = vol.Schema({vol.Required(CONF_TOGETHER_DISTANCE): DISTANCE_SELECTOR})


def _schema(include_person: bool) -> vol.Schema:
    """Build the relationship form."""
    fields = {}
    if include_person:
        fields[vol.Required(CONF_PERSON)] = PERSON_SELECTOR
    fields[vol.Optional(CONF_CHILDREN)] = PEOPLE_SELECTOR
    fields[vol.Optional(CONF_PETS)] = PEOPLE_SELECTOR
    fields[vol.Optional(CONF_DATE_OF_BIRTH)] = selector.DateSelector()
    fields[vol.Optional(CONF_RESIDENT, default=True)] = selector.BooleanSelector()
    fields[vol.Optional(CONF_CALENDARS)] = CALENDARS_SELECTOR
    fields[vol.Optional(CONF_NOTIFY_ENTITY)] = NOTIFY_SELECTOR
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
    if any(
        not entity_id.startswith("calendar.") or hass.states.get(entity_id) is None
        for entity_id in values.get(CONF_CALENDARS, [])
    ):
        return {CONF_CALENDARS: "invalid_calendar"}
    notify_entity = values.get(CONF_NOTIFY_ENTITY)
    if notify_entity and (
        not notify_entity.startswith("notify.") or hass.states.get(notify_entity) is None
    ):
        return {CONF_NOTIFY_ENTITY: "invalid_notify_entity"}
    if (
        values.get(CONF_DATE_OF_BIRTH)
        and cv.date(values[CONF_DATE_OF_BIRTH]) > dt_util.now().date()
    ):
        return {CONF_DATE_OF_BIRTH: "future_date_of_birth"}
    return {}


def _options(values: dict[str, Any]) -> dict[str, Any]:
    """Normalize relationship options for storage."""
    options = {
        CONF_CHILDREN: values.get(CONF_CHILDREN, []),
        CONF_PETS: values.get(CONF_PETS, []),
        CONF_CALENDARS: values.get(CONF_CALENDARS, []),
        CONF_NOTIFY_ENTITY: values.get(CONF_NOTIFY_ENTITY),
        CONF_RESIDENT: values.get(CONF_RESIDENT, True),
    }
    if dob := values.get(CONF_DATE_OF_BIRTH):
        options[CONF_DATE_OF_BIRTH] = cv.date(dob).isoformat()
    return options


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
                    options=_options(user_input),
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_schema(True), user_input),
            errors=errors,
        )

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Create default shared settings for existing and new installations."""
        if person := discovery_info.get(CONF_PERSON):
            await self.async_set_unique_id(person)
            self._abort_if_unique_id_configured()
            state = self.hass.states.get(person)
            name = state.name if state else person.split(".", 1)[1]
            return self.async_create_entry(
                title=name, data={CONF_PERSON: person}, options=_options({})
            )
        await self.async_set_unique_id(ENTRY_TYPE_SETTINGS)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Family settings",
            data={CONF_ENTRY_TYPE: ENTRY_TYPE_SETTINGS},
            options={CONF_TOGETHER_DISTANCE: DEFAULT_TOGETHER_DISTANCE},
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> "FamilyOptionsFlow":
        """Return the relationship editor."""
        return FamilyOptionsFlow()


class FamilyOptionsFlow(config_entries.OptionsFlow):
    """Edit a person's family relationships."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Update children and pets."""
        if self.config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS:
            if user_input is not None and math.isfinite(user_input[CONF_TOGETHER_DISTANCE]):
                return self.async_create_entry(title="", data=user_input)
            return self.async_show_form(
                step_id="init",
                data_schema=self.add_suggested_values_to_schema(
                    DISTANCE_SCHEMA,
                    user_input if user_input is not None else self.config_entry.options,
                ),
                errors={CONF_TOGETHER_DISTANCE: "invalid_distance"} if user_input else {},
            )

        errors = {}
        if user_input is not None:
            errors = _validate(
                self.hass, self.config_entry.data[CONF_PERSON], user_input
            )
            if not errors:
                return self.async_create_entry(
                    title="",
                    data=_options(user_input),
                )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _schema(False),
                user_input if user_input is not None else self.config_entry.options,
            ),
            errors=errors,
        )
