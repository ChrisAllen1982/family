"""Test family relationship configuration."""

import pytest

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.family.const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_NOTIFY_ENTITY,
    CONF_PERSON,
    CONF_PETS,
    DOMAIN,
)


async def test_person_calendar_configuration(hass):
    """Create, edit, reload, and clear a person's calendar associations."""
    for entity_id, state in (
        ("person.parent", "home"),
        ("person.child", "home"),
        ("calendar.home", "off"),
        ("calendar.work", "off"),
        ("notify.phone", "unknown"),
    ):
        hass.states.async_set(entity_id, state)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_PERSON: "person.parent",
            CONF_CHILDREN: ["person.child"],
            CONF_CALENDARS: ["calendar.home", "calendar.work"],
            CONF_NOTIFY_ENTITY: "notify.phone",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.options[CONF_CALENDARS] == ["calendar.home", "calendar.work"]
    assert hass.states.get("family.parent").attributes[CONF_CALENDARS] == [
        "calendar.home",
        "calendar.work",
    ]

    options = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"],
        {
            CONF_CHILDREN: ["person.child"],
            CONF_CALENDARS: ["calendar.work"],
            CONF_NOTIFY_ENTITY: "notify.phone",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("family.parent").attributes[CONF_CALENDARS] == [
        "calendar.work"
    ]
    assert entry.options[CONF_CHILDREN] == ["person.child"]
    assert entry.options[CONF_NOTIFY_ENTITY] == "notify.phone"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("family.parent").attributes[CONF_CALENDARS] == [
        "calendar.work"
    ]

    options = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"],
        {CONF_CHILDREN: ["person.child"], CONF_NOTIFY_ENTITY: "notify.phone"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_CALENDARS] == []
    assert hass.states.get("family.parent").attributes[CONF_CALENDARS] == []


async def test_reject_invalid_calendars(hass):
    """Reject missing entities and entities outside the calendar domain."""
    hass.states.async_set("person.parent", "home")
    hass.states.async_set("sensor.not_a_calendar", "on")
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.parent", CONF_CALENDARS: ["calendar.missing"]},
    )
    assert result["errors"] == {CONF_CALENDARS: "invalid_calendar"}
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {CONF_PERSON: "person.parent", CONF_CALENDARS: ["sensor.not_a_calendar"]},
        )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PERSON: "person.parent"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert hass.states.get("family.parent").attributes[CONF_CALENDARS] == []
    options = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_CALENDARS: ["calendar.missing"]}
    )
    assert result["errors"] == {CONF_CALENDARS: "invalid_calendar"}
    assert entry.options[CONF_CALENDARS] == []


async def test_create_edit_and_reload_relationships(hass):
    """Relationships are editable, persistent, and exposed by a family entity."""
    for entity_id in ("person.parent", "person.child", "person.pet"):
        hass.states.async_set(entity_id, "home")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PERSON: "person.parent",
            CONF_CHILDREN: ["person.child"],
            CONF_PETS: ["person.pet"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()

    member = hass.states.get("family.parent")
    assert member is not None
    assert member.state == "home"
    assert member.attributes[CONF_PERSON] == "person.parent"
    assert member.attributes[CONF_CHILDREN] == ["person.child"]
    assert member.attributes[CONF_PETS] == ["person.pet"]
    assert hass.states.get("sensor.parent_family") is None

    options = await hass.config_entries.options.async_init(entry.entry_id)
    invalid = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_CHILDREN: ["person.parent"]}
    )
    assert invalid["errors"] == {CONF_CHILDREN: "self_reference"}
    options = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_PETS: ["person.pet"]}
    )
    assert options["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    member = hass.states.get("family.parent")
    assert member is not None
    assert member.state == "home"
    assert member.attributes[CONF_CHILDREN] == []
    assert member.attributes[CONF_PETS] == ["person.pet"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    member = hass.states.get("family.parent")
    assert member is not None
    assert member.attributes[CONF_CHILDREN] == []
    assert member.attributes[CONF_PETS] == ["person.pet"]


async def test_remove_legacy_relationship_sensor(hass):
    """Remove only the old sensor belonging to the configured entry."""
    hass.states.async_set("person.parent", "home")
    entry = MockConfigEntry(
        domain=DOMAIN, title="Parent", data={CONF_PERSON: "person.parent"}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old_sensor = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        entry.entry_id,
        config_entry=entry,
        suggested_object_id="parent_family",
    )
    other_sensor = registry.async_get_or_create(
        "sensor", DOMAIN, "other", suggested_object_id="other_family"
    )
    disabled = MockConfigEntry(
        domain=DOMAIN,
        title="Disabled",
        data={CONF_PERSON: "person.disabled"},
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    )
    disabled.add_to_hass(hass)
    disabled_sensor = registry.async_get_or_create(
        "sensor", DOMAIN, disabled.entry_id, config_entry=disabled
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(old_sensor.entity_id) is None
    assert registry.async_get(disabled_sensor.entity_id) is None
    assert registry.async_get(other_sensor.entity_id) is not None
    assert hass.states.get("family.parent") is not None


async def test_relationship_updates_when_member_set_is_unchanged(hass):
    """Changing a child to a pet still refreshes the relationship attributes."""
    for entity_id in ("person.parent", "person.child"):
        hass.states.async_set(entity_id, "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Parent",
        data={CONF_PERSON: "person.parent"},
        options={CONF_CHILDREN: ["person.child"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(
        entry, options={CONF_PETS: ["person.child"]}
    )
    await hass.async_block_till_done()
    member = hass.states.get("family.parent")
    assert member.attributes[CONF_CHILDREN] == []
    assert member.attributes[CONF_PETS] == ["person.child"]


async def test_unloaded_entry_clears_relationship_attributes_on_linked_member(hass):
    """Keep a linked member but remove relationships from its unloaded entry."""
    for entity_id in ("person.parent", "person.child", "person.other"):
        hass.states.async_set(entity_id, "home")
    parent = MockConfigEntry(
        domain=DOMAIN,
        title="Parent",
        data={CONF_PERSON: "person.parent"},
        options={CONF_CHILDREN: ["person.child"]},
    )
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={CONF_PERSON: "person.other"},
        options={CONF_CHILDREN: ["person.parent"]},
    )
    parent.add_to_hass(hass)
    assert await hass.config_entries.async_setup(parent.entry_id)
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("family.parent").attributes[CONF_CHILDREN] == ["person.child"]
    assert await hass.config_entries.async_unload(parent.entry_id)
    await hass.async_block_till_done()
    member = hass.states.get("family.parent")
    assert member is not None
    assert CONF_CHILDREN not in member.attributes
    assert CONF_PERSON not in member.attributes


async def test_reject_invalid_and_duplicate_relationships(hass):
    """Reject self-links, missing people, and duplicate person entries."""
    hass.states.async_set("person.parent", "home")
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.parent", CONF_CHILDREN: ["person.parent"]},
    )
    assert result["errors"] == {CONF_CHILDREN: "self_reference"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.parent", CONF_PETS: ["person.missing"]},
    )
    assert result["errors"] == {CONF_PETS: "invalid_person"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PERSON: "person.parent"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    duplicate = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    duplicate = await hass.config_entries.flow.async_configure(
        duplicate["flow_id"], {CONF_PERSON: "person.parent"}
    )
    assert duplicate["type"] is FlowResultType.ABORT
    assert duplicate["reason"] == "already_configured"
