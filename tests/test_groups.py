"""Tests for family groups and residence switches."""

from datetime import datetime
from inspect import signature

from homeassistant import config_entries
from homeassistant.components.group.entity import Group
from homeassistant.core import State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.family.const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_DATE_OF_BIRTH,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    CONF_RESIDENT,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)


def members(hass, group):
    return set(hass.states.get(f"group.{group}").attributes["entity_id"])


async def add_entry(hass, person, options=None):
    entry = MockConfigEntry(
        domain=DOMAIN, title=person, data={CONF_PERSON: person}, options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_groups_support_required_creation_context(hass, monkeypatch):
    create_group = Group.async_create_group
    contexts = []

    async def create_group_with_context(hass, name, *, context, **kwargs):
        contexts.append(context)
        if "context" in signature(create_group).parameters:
            kwargs["context"] = context
        return await create_group(hass, name, **kwargs)

    monkeypatch.setattr(Group, "async_create_group", staticmethod(create_group_with_context))
    hass.states.async_set("person.parent", "home")
    await add_entry(hass, "person.parent")

    assert contexts == [None] * 6
    assert members(hass, "residents") == {"person.parent"}


async def test_groups_residence_and_relationship_updates(hass):
    for member in ("parent", "other", "child", "pet"):
        hass.states.async_set(f"person.{member}", "home")
    parent = await add_entry(
        hass, "person.parent", {CONF_CHILDREN: ["person.child"], CONF_PETS: ["person.pet"]}
    )
    other = await add_entry(hass, "person.other", {CONF_CHILDREN: ["person.child"]})
    assert members(hass, "parents") == {"person.parent", "person.other"}
    assert members(hass, "children") == {"person.child"}
    assert members(hass, "pets") == {"person.pet"}
    assert members(hass, "residents") == {
        "person.parent", "person.other", "person.child", "person.pet"
    }
    assert members(hass, "adults") == {"person.parent", "person.other"}
    assert members(hass, "resident_adults") == {"person.parent", "person.other"}
    assert hass.states.get("switch.pet_resident") is None

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.parent_resident"}, blocking=True
    )
    assert "person.parent" not in members(hass, "residents")
    assert "person.parent" in members(hass, "adults")
    assert "person.parent" not in members(hass, "resident_adults")

    hass.config_entries.async_update_entry(parent, options={CONF_PETS: ["person.pet"]})
    await hass.async_block_till_done()
    assert members(hass, "children") == {"person.child"}
    assert members(hass, "parents") == {"person.other"}
    hass.config_entries.async_update_entry(other, options={})
    await hass.async_block_till_done()
    assert members(hass, "children") == set()
    assert hass.states.get("switch.child_resident") is None


async def test_birthdays_and_resident_adults(hass, freezer):
    for member in ("parent", "child", "pet"):
        hass.states.async_set(f"person.{member}", "home")
    freezer.move_to(datetime(2026, 12, 22, 12, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    await add_entry(
        hass, "person.child", {CONF_DATE_OF_BIRTH: "2010-12-23", CONF_RESIDENT: False}
    )
    await add_entry(
        hass, "person.parent", {CONF_CHILDREN: ["person.child"], CONF_PETS: ["person.pet"]}
    )
    assert members(hass, "adults") == {"person.parent"}
    assert "person.child" not in members(hass, "residents")

    freezer.move_to(datetime(2026, 12, 23, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert members(hass, "adults") == {"person.parent", "person.child"}
    assert members(hass, "resident_adults") == {"person.parent"}
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.child_resident"}, blocking=True
    )
    assert members(hass, "resident_adults") == {"person.parent", "person.child"}


async def test_residence_restores_across_settings_reload(hass):
    hass.states.async_set("person.child", "home")
    mock_restore_cache(hass, [State("switch.child_resident", "off")])
    await add_entry(hass, "person.child", {CONF_RESIDENT: True})
    assert hass.states.is_state("switch.child_resident", "off")
    assert members(hass, "residents") == set()
    settings = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
    )
    assert await hass.config_entries.async_reload(settings.entry_id)
    await hass.async_block_till_done()
    assert hass.states.is_state("switch.child_resident", "off")
    assert members(hass, "residents") == set()


async def test_existing_group_is_not_overwritten(hass):
    hass.states.async_set("person.parent", "home")
    hass.states.async_set("group.parents", "on", {"entity_id": ["person.existing"]})
    await add_entry(hass, "person.parent")
    assert members(hass, "parents") == {"person.existing"}
    assert hass.states.get("group.residents") is None


async def test_date_and_residence_configuration(hass):
    hass.states.async_set("person.child", "home")
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.child", CONF_DATE_OF_BIRTH: "2999-01-01", CONF_RESIDENT: False},
    )
    assert result["errors"] == {CONF_DATE_OF_BIRTH: "future_date_of_birth"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_PERSON: "person.child", CONF_DATE_OF_BIRTH: "2010-12-23", CONF_RESIDENT: False},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert result["result"].options[CONF_DATE_OF_BIRTH] == "2010-12-23"
    assert hass.states.is_state("switch.child_resident", "off")
    assert hass.states.get("family.child").attributes[CONF_DATE_OF_BIRTH] == "2010-12-23"


async def test_default_updates_until_switch_is_changed(hass):
    for member in ("parent", "child"):
        hass.states.async_set(f"person.{member}", "home")
    await add_entry(hass, "person.parent", {CONF_CHILDREN: ["person.child"]})
    assert hass.states.is_state("switch.child_resident", "on")
    child = await add_entry(hass, "person.child", {CONF_RESIDENT: False})
    assert hass.states.is_state("switch.child_resident", "off")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.child_resident"}, blocking=True
    )
    hass.config_entries.async_update_entry(child, options={CONF_RESIDENT: True})
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(child, options={CONF_RESIDENT: False})
    await hass.async_block_till_done()
    assert hass.states.is_state("switch.child_resident", "on")


async def test_member_entities_belong_to_same_device(hass):
    for member in ("parent", "child"):
        hass.states.async_set(f"person.{member}", "home")
    parent = await add_entry(hass, "person.parent", {CONF_CHILDREN: ["person.child"]})
    child = await add_entry(
        hass, "person.child", {CONF_CALENDARS: ["calendar.child"]}
    )
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "person.child")})
    assert device is not None
    registry = er.async_get(hass)
    for entity_id in (
        "family.child",
        "calendar.child_obligations",
        "sensor.child_next_obligation",
        "sensor.child_next_hard_obligation",
        "switch.child_resident",
    ):
        assert registry.async_get(entity_id).device_id == device.id

    await hass.config_entries.async_remove(child.entry_id)
    hass.config_entries.async_update_entry(parent, options={})
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "person.child")}) is None
    assert hass.states.get("switch.child_resident") is None
    assert hass.states.get("calendar.child_obligations") is None
