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

from custom_components.family.const import (
    CONF_CHILDREN,
    CONF_NOTIFY_ENTITY,
    CONF_PERSON,
    CONF_PETS,
    DOMAIN,
)


class TestNotificationEntity(NotifyEntity):
    """A notification destination for exercising the real notify entity service."""

    __test__ = False
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, entity_id):
        self.entity_id = entity_id
        self._attr_unique_id = entity_id
        self.async_send_message = AsyncMock()


async def _add_family(hass, person, destination=None, *, children=(), pets=()):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=person,
        data={CONF_PERSON: person},
        options={
            CONF_NOTIFY_ENTITY: destination,
            CONF_CHILDREN: list(children),
            CONF_PETS: list(pets),
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _add_destination(hass, entity_id):
    entity = TestNotificationEntity(entity_id)
    await hass.data[DATA_COMPONENT].async_add_entities([entity])
    return entity


async def _call(hass, action, **data):
    await hass.services.async_call(DOMAIN, action, data, blocking=True)


async def test_broadcast_and_person_actions_route_to_notify_entities(hass):
    """Route both action forms and skip people without a destination."""
    await _add_family(hass, "person.chris", "notify.chris_phone")
    await _add_family(hass, "person.katy", "notify.katy_phone")
    await _add_family(hass, "person.harry")
    chris = await _add_destination(hass, "notify.chris_phone")
    katy = await _add_destination(hass, "notify.katy_phone")

    await _call(hass, "notify", message="Hello", title="Family")
    chris.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    katy.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    chris.async_send_message.reset_mock()
    katy.async_send_message.reset_mock()

    await _call(hass, "notify", message="Chris", member="person.chris")
    await _call(hass, "notify_katy", message="Katy")
    chris.async_send_message.assert_awaited_once_with(message="Chris")
    katy.async_send_message.assert_awaited_once_with(message="Katy")

    descriptions = await async_get_all_descriptions(hass)
    assert "member" in descriptions[DOMAIN]["notify"]["fields"]
    assert "message" in descriptions[DOMAIN]["notify_katy"]["fields"]
    with pytest.raises(ServiceValidationError, match="No notification entity"):
        await _call(hass, "notify_harry", message="Hi")
    with pytest.raises(ServiceValidationError, match="No loaded Family entry"):
        await _call(hass, "notify", message="Hi", member="person.unknown")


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
        await _call(hass, "notify", message="Hello")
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
    await _call(hass, "notify_chris", message="Updated")
    first.async_send_message.assert_not_awaited()
    second.async_send_message.assert_awaited_once_with(message="Updated")

    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="No Family notification"):
        await _call(hass, "notify", message="Hello")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "notify_chris")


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
    hass.services.async_register(DOMAIN, "notify_second", other_action)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Second", data={CONF_PERSON: "person.second"}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _call(hass, "notify_second", message="Existing")
    other_action.assert_awaited_once()

    replacement = AsyncMock()
    hass.services.async_register(DOMAIN, "notify_first", replacement)
    first = next(
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_PERSON) == "person.first"
    )
    assert await hass.config_entries.async_unload(first.entry_id)
    await _call(hass, "notify_first", message="Replacement")
    replacement.assert_awaited_once()


async def test_reserved_person_alias_does_not_replace_relationship_action(hass, caplog):
    """A reserved alias does not prevent the person from being configured."""
    hass.states.async_set("person.parents", "home")
    await _add_family(hass, "person.parents", "notify.phone")
    phone = await _add_destination(hass, "notify.phone")
    assert "Cannot register family.notify_parents" in caplog.text
    await _call(hass, "notify", member="person.parents", message="Hello")
    phone.async_send_message.assert_awaited_once_with(message="Hello")
    with pytest.raises(ServiceValidationError, match="No Family notification"):
        await _call(
            hass, "notify_parents", entity_id="person.parents", message="Hello"
        )


async def test_notify_parents_and_owners_use_relationship_lookups(hass):
    """Notify direct parents, and owners plus deduplicated ancestors."""
    for person in ("pet", "child", "owner", "parent", "grandparent", "unrelated"):
        hass.states.async_set(f"person.{person}", "home")
    await _add_family(
        hass, "person.owner", "notify.owner", children=["person.child"],
        pets=["person.pet"]
    )
    await _add_family(
        hass, "person.parent", "notify.parent",
        children=["person.owner", "person.child"], pets=["person.pet"]
    )
    await _add_family(
        hass, "person.grandparent", "notify.grandparent", children=["person.parent"]
    )
    await _add_family(hass, "person.unrelated", "notify.unrelated")
    owner = await _add_destination(hass, "notify.owner")
    parent = await _add_destination(hass, "notify.parent")
    grandparent = await _add_destination(hass, "notify.grandparent")
    unrelated = await _add_destination(hass, "notify.unrelated")

    await hass.services.async_call(
        DOMAIN, "notify_parents",
        {"entity_id": "person.child", "message": "Hello", "title": "Family"},
        blocking=True,
    )
    owner.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    parent.async_send_message.assert_awaited_once_with(message="Hello", title="Family")
    grandparent.async_send_message.assert_not_awaited()
    unrelated.async_send_message.assert_not_awaited()
    owner.async_send_message.reset_mock()
    parent.async_send_message.reset_mock()

    await hass.services.async_call(
        DOMAIN, "notify_owners", {"entity_id": "person.pet", "message": "Pet"},
        blocking=True,
    )
    owner.async_send_message.assert_awaited_once_with(message="Pet")
    parent.async_send_message.assert_awaited_once_with(message="Pet")
    grandparent.async_send_message.assert_awaited_once_with(message="Pet")
    unrelated.async_send_message.assert_not_awaited()

    descriptions = await async_get_all_descriptions(hass)
    assert "entity_id" in descriptions[DOMAIN]["notify_owners"]["fields"]
    assert "message" in descriptions[DOMAIN]["notify_parents"]["fields"]


async def test_relationship_notifications_report_errors_and_continue(hass):
    """Skip unconfigured recipients, continue on delivery errors, reject no matches."""
    for person in ("child", "first", "second", "third", "stranger"):
        hass.states.async_set(f"person.{person}", "home")
    await _add_family(
        hass, "person.first", "notify.first", children=["person.child"]
    )
    await _add_family(
        hass, "person.second", "notify.second", children=["person.child"]
    )
    await _add_family(hass, "person.third", children=["person.child"])
    first = await _add_destination(hass, "notify.first")
    second = await _add_destination(hass, "notify.second")
    first.async_send_message.side_effect = HomeAssistantError("Delivery failed")
    with pytest.raises(HomeAssistantError, match="person.first"):
        await hass.services.async_call(
            DOMAIN, "notify_parents",
            {"entity_id": "person.child", "message": "Hello"}, blocking=True,
        )
    second.async_send_message.assert_awaited_once_with(message="Hello")

    with pytest.raises(ServiceValidationError, match="No Family notification"):
        await hass.services.async_call(
            DOMAIN, "notify_parents",
            {"entity_id": "person.stranger", "message": "Hello"}, blocking=True,
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "notify_owners",
            {"entity_id": "person.missing", "message": "Hello"}, blocking=True,
        )
