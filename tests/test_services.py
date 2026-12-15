"""Test family relationship actions."""

import pytest
import voluptuous as vol

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.family.const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN


async def _add_family(hass, person, *, children=(), pets=()):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=person,
        data={CONF_PERSON: person},
        options={CONF_CHILDREN: list(children), CONF_PETS: list(pets)},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _call(hass, action, entity_id):
    return await hass.services.async_call(
        DOMAIN,
        action,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
        return_response=True,
    )


async def test_parents_and_owners_include_ancestors_without_cycles(hass):
    """Find direct parents and all unique owners and their ancestors."""
    for person in ("pet", "owner", "other", "parent", "grandparent", "stranger"):
        hass.states.async_set(f"person.{person}", "home")

    await _add_family(
        hass, "person.owner", children=["person.grandparent"], pets=["person.pet"]
    )
    await _add_family(hass, "person.other", pets=["person.pet"])
    await _add_family(
        hass, "person.parent", children=["person.owner", "person.other"]
    )
    await _add_family(hass, "person.grandparent", children=["person.parent"])

    assert await _call(hass, "get_parents", "person.owner") == {
        "parents": ["person.parent"]
    }
    assert await _call(hass, "get_owners", "person.pet") == {
        "owners": [
            "person.grandparent",
            "person.other",
            "person.owner",
            "person.parent",
        ]
    }
    assert await _call(hass, "get_parents", "person.stranger") == {"parents": []}
    assert await _call(hass, "get_owners", "person.stranger") == {"owners": []}


async def test_actions_reflect_updated_and_unloaded_entries(hass):
    """Return current options and ignore unloaded Family entries."""
    for person in ("pet", "owner", "child"):
        hass.states.async_set(f"person.{person}", "home")
    entry = await _add_family(hass, "person.owner", pets=["person.pet"])
    assert await _call(hass, "get_owners", "person.pet") == {
        "owners": ["person.owner"]
    }

    hass.config_entries.async_update_entry(
        entry, options={CONF_CHILDREN: ["person.child"], CONF_PETS: []}
    )
    assert await _call(hass, "get_owners", "person.pet") == {"owners": []}
    assert await _call(hass, "get_parents", "person.child") == {
        "parents": ["person.owner"]
    }
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await _call(hass, "get_parents", "person.child") == {"parents": []}


async def test_actions_validate_input_and_work_without_entries(hass):
    """Actions are registered without entries and reject invalid targets."""
    assert await async_setup_component(hass, DOMAIN, {})
    hass.states.async_set("person.unrelated", "home")
    assert await _call(hass, "get_owners", "person.unrelated") == {"owners": []}

    descriptions = await async_get_all_descriptions(hass)
    for action in ("get_owners", "get_parents"):
        selector = descriptions[DOMAIN][action]["fields"][ATTR_ENTITY_ID]["selector"]
        assert selector["entity"]["domain"] == ["person"]
        assert selector["entity"]["multiple"] is False
        with pytest.raises(ServiceValidationError):
            await _call(hass, action, "person.missing")
        with pytest.raises(vol.Invalid):
            await _call(hass, action, "sensor.not_a_person")
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, action, {}, blocking=True, return_response=True
            )
