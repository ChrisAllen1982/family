"""Test family notification configuration and actions."""

from unittest.mock import AsyncMock

import pytest

from homeassistant.components.notify import (
    DATA_COMPONENT,
    NotifyEntity,
    NotifyEntityFeature,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.service import async_get_all_descriptions
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.family.const import CONF_NOTIFY_ENTITY, CONF_PERSON, DOMAIN


class TestNotificationEntity(NotifyEntity):
    """A notification destination for exercising the real notify entity service."""

    __test__ = False
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, entity_id):
        self.entity_id = entity_id
        self._attr_unique_id = entity_id
        self.async_send_message = AsyncMock()


async def _add_family(hass, person, destination=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=person,
        data={CONF_PERSON: person},
        options={CONF_NOTIFY_ENTITY: destination},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _add_destination(hass, entity_id):
    entity = TestNotificationEntity(entity_id)
    await hass.data[DATA_COMPONENT].async_add_entities([entity])
    return entity


async def _call(hass, action, **data):
    await hass.services.async_call("notify", action, data, blocking=True)


async def test_broadcast_and_person_actions_route_to_notify_entities(hass):
    """Route both action forms and skip people without a destination."""
    await _add_family(hass, "person.chris", "notify.chris_phone")
    await _add_family(hass, "person.katy", "notify.katy_phone")
    await _add_family(hass, "person.harry")
    chris = await _add_destination(hass, "notify.chris_phone")
    katy = await _add_destination(hass, "notify.katy_phone")

    await _call(hass, "family", message="Hello", title="Family")
    chris.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    katy.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    chris.async_send_message.reset_mock()
    katy.async_send_message.reset_mock()

    await _call(hass, "family", message="Chris", member="person.chris")
    await _call(hass, "family_katy", message="Katy")
    chris.async_send_message.assert_awaited_once_with(message="Chris")
    katy.async_send_message.assert_awaited_once_with(message="Katy")

    descriptions = await async_get_all_descriptions(hass)
    assert "member" in descriptions["notify"]["family"]["fields"]
    assert "message" in descriptions["notify"]["family_katy"]["fields"]
    with pytest.raises(ServiceValidationError, match="No notification entity"):
        await _call(hass, "family_harry", message="Hi")
    with pytest.raises(ServiceValidationError, match="No loaded Family entry"):
        await _call(hass, "family", message="Hi", member="person.unknown")


async def test_broadcast_continues_after_failure_and_reports_it(hass):
    """Attempt remaining deliveries even if an entity fails or disappears."""
    await _add_family(hass, "person.a", "notify.a")
    await _add_family(hass, "person.b", "notify.b")
    await _add_family(hass, "person.c", "notify.missing")
    await _add_family(hass, "person.d", "notify.d")
    first = await _add_destination(hass, "notify.a")
    second = await _add_destination(hass, "notify.b")
    unavailable = await _add_destination(hass, "notify.d")
    unavailable._attr_available = False
    unavailable.async_write_ha_state()
    first.async_send_message.side_effect = HomeAssistantError("Delivery failed")

    with pytest.raises(HomeAssistantError, match=r"person.a.*person.c.*person.d"):
        await _call(hass, "family", message="Hello")
    second.async_send_message.assert_awaited_once_with(message="Hello")
    unavailable.async_send_message.assert_not_awaited()


async def test_changes_and_unload_update_notification_routing(hass):
    """Read current options, reject empty broadcasts, and unregister aliases."""
    entry = await _add_family(hass, "person.chris", "notify.first")
    first = await _add_destination(hass, "notify.first")
    second = await _add_destination(hass, "notify.second")
    hass.config_entries.async_update_entry(
        entry, options={CONF_NOTIFY_ENTITY: "notify.second"}
    )
    await hass.async_block_till_done()
    await _call(hass, "family_chris", message="Updated")
    first.async_send_message.assert_not_awaited()
    second.async_send_message.assert_awaited_once_with(message="Updated")

    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="No Family notification"):
        await _call(hass, "family", message="Hello")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service("notify", "family_chris")


async def test_notification_entity_config_form(hass):
    """Validate, persist, and clear the optional destination."""
    hass.states.async_set("person.chris", "home")
    hass.states.async_set("notify.phone", "unknown")
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.chris", CONF_NOTIFY_ENTITY: "notify.missing"},
    )
    assert result["errors"] == {CONF_NOTIFY_ENTITY: "invalid_notify_entity"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.chris", CONF_NOTIFY_ENTITY: "notify.phone"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.options[CONF_NOTIFY_ENTITY] == "notify.phone"

    options = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(options["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not entry.options.get(CONF_NOTIFY_ENTITY)


async def test_existing_actions_are_not_overwritten_or_removed(hass):
    """Do not overwrite an existing action or remove a later replacement."""
    await _add_family(hass, "person.first")
    other_action = AsyncMock()
    hass.services.async_register("notify", "family_second", other_action)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Second", data={CONF_PERSON: "person.second"}
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await _call(hass, "family_second", message="Existing")
    other_action.assert_awaited_once()

    replacement = AsyncMock()
    hass.services.async_register("notify", "family_first", replacement)
    first = next(
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_PERSON) == "person.first"
    )
    assert await hass.config_entries.async_unload(first.entry_id)
    await _call(hass, "family_first", message="Replacement")
    replacement.assert_awaited_once()
