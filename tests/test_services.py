"""Test family relationship actions."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.helpers.script import Script
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.family.const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN


async def _add_family(hass, person, *, children=(), pets=()):
    for existing in hass.config_entries.async_entries(DOMAIN):
        if existing.data.get(CONF_PERSON) == person:
            hass.config_entries.async_update_entry(
                existing, options={CONF_CHILDREN: list(children), CONF_PETS: list(pets)}
            )
            await hass.async_block_till_done()
            return existing
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=person,
        data={CONF_PERSON: person},
        options={CONF_CHILDREN: list(children), CONF_PETS: list(pets)},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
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


async def test_action_tools_execute_script(hass):
    """Run the same action and response sequence as the Actions tool."""
    for entity_id in ("person.chris", "person.fudge"):
        hass.states.async_set(entity_id, "home")
    await _add_family(
        hass,
        "person.chris",
        children=["person.grace", "person.harry", "person.ivy", "person.max"],
        pets=["person.fudge"],
    )
    sequence = cv.SCRIPT_SCHEMA(
        [
            {
                "action": "family.get_owners",
                "data": {"entity_id": "person.fudge"},
                "response_variable": "service_result",
            },
            {"stop": "done", "response_variable": "service_result"},
        ]
    )
    result = await Script(hass, sequence, "Action tools", DOMAIN).async_run()
    assert result is not None
    assert result.service_response == {"owners": ["person.chris"]}


async def test_invalid_entry_does_not_break_other_relationships(hass, caplog):
    """A loaded legacy entry without a person does not break valid lookups."""
    hass.states.async_set("person.fudge", "home")
    entry = await _add_family(hass, "person.chris", pets=["person.fudge"])
    invalid = SimpleNamespace(
        entry_id="legacy", state=ConfigEntryState.LOADED, data={}, options={}
    )
    with patch.object(
        hass.config_entries, "async_entries", return_value=[invalid, entry]
    ):
        assert await _call(hass, "get_owners", "person.fudge") == {
            "owners": ["person.chris"]
        }
    assert "Skipping Family entry legacy" in caplog.text


async def test_entry_without_person_fails_setup_with_clear_error(hass):
    """Reject an invalid legacy entry before setting up the sensor."""
    entry = MockConfigEntry(domain=DOMAIN, title="Family", data={})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "missing_configured_person"
