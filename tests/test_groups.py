"""Tests for family groups and residence switches."""

from datetime import datetime

from homeassistant import config_entries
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
    for existing in hass.config_entries.async_entries(DOMAIN):
        if existing.data.get(CONF_PERSON) == person:
            hass.config_entries.async_update_entry(existing, options=options or {})
            await hass.async_block_till_done()
            return existing
    entry = MockConfigEntry(
        domain=DOMAIN, title=person, data={CONF_PERSON: person}, options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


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
        "person.parent", "person.other", "person.child"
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
    assert hass.states.get("switch.child_resident") is not None


async def test_residents_excludes_pets_even_when_also_children(hass):
    for member in ("parent", "child"):
        hass.states.async_set(f"person.{member}", "home")
    entry = await add_entry(
        hass, "person.parent", {CONF_CHILDREN: ["person.child"], CONF_PETS: ["person.child"]}
    )
    assert members(hass, "residents") == {"person.parent"}
    assert members(hass, "children") == {"person.child"}
    assert members(hass, "pets") == {"person.child"}

    hass.config_entries.async_update_entry(entry, options={CONF_CHILDREN: ["person.child"]})
    await hass.async_block_till_done()
    assert members(hass, "residents") == {"person.parent", "person.child"}
    assert members(hass, "pets") == set()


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


async def test_person_entries_own_entities_and_remain_after_unlink(hass):
    for member in ("parent", "child"):
        hass.states.async_set(f"person.{member}", "home")
    parent = await add_entry(hass, "person.parent", {CONF_CHILDREN: ["person.child"]})
    child = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_PERSON) == "person.child"
    )
    settings = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
    )
    registry = er.async_get(hass)
    for member, entry in (("parent", parent), ("child", child)):
        device = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, f"person.{member}")}
        )
        assert device.config_entries == {entry.entry_id}
        for entity_id in (
            f"family.{member}",
            f"switch.{member}_resident",
        ):
            registered = registry.async_get(entity_id)
            assert registered.config_entry_id == entry.entry_id
            assert registered.device_id == device.id
    assert {
        entry.entity_id
        for entry in er.async_entries_for_config_entry(registry, settings.entry_id)
    } == {
        f"group.{name}"
        for name in ("residents", "parents", "children", "pets", "adults", "resident_adults")
    } | {"binary_sensor.family_scheduled_home"}

    hass.config_entries.async_update_entry(parent, options={})
    await hass.async_block_till_done()
    assert child in hass.config_entries.async_entries(DOMAIN)
    assert hass.states.get("family.child") is not None
    assert await hass.config_entries.async_reload(child.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get("family.child").config_entry_id == child.entry_id


async def test_migrates_existing_member_registry_without_losing_customizations(hass):
    hass.states.async_set("person.parent", "home")
    settings = MockConfigEntry(
        domain=DOMAIN,
        title="Family settings",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_SETTINGS},
        options={"together_distance": 50},
    )
    parent = MockConfigEntry(
        domain=DOMAIN, title="Parent", data={CONF_PERSON: "person.parent"},
        options={CONF_CALENDARS: ["calendar.parent"]},
    )
    settings.add_to_hass(hass)
    parent.add_to_hass(hass)
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=settings.entry_id,
        identifiers={(DOMAIN, "person.parent")},
        name="Parent",
    )
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        DOMAIN, DOMAIN, "member:person.parent", config_entry=settings,
        device_id=device.id, suggested_object_id="custom_parent",
    )
    disabled = registry.async_get_or_create(
        "sensor", DOMAIN, "next_obligation:person.parent:hard",
        config_entry=settings, device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    registry.async_update_entity(old.entity_id, name="Custom name")

    assert await hass.config_entries.async_setup(parent.entry_id)
    await hass.async_block_till_done()
    migrated = registry.async_get(old.entity_id)
    assert migrated.config_entry_id == parent.entry_id
    assert migrated.name == "Custom name"
    assert migrated.device_id == device.id
    migrated_disabled = registry.async_get(disabled.entity_id)
    assert migrated_disabled.config_entry_id == parent.entry_id
    assert migrated_disabled.disabled_by == er.RegistryEntryDisabler.USER
    assert devices.async_get(device.id).config_entries == {parent.entry_id}
    assert hass.states.get(old.entity_id) is not None


async def test_disabled_shared_group_does_not_prevent_settings_reload(hass):
    hass.states.async_set("person.parent", "home")
    await add_entry(hass, "person.parent")
    settings = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
    )
    registry = er.async_get(hass)
    registry.async_update_entity(
        "group.parents", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(settings.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get("group.parents").config_entry_id == settings.entry_id
    assert members(hass, "residents") == {"person.parent"}


async def test_person_relationship_groups_follow_options_and_reload(hass):
    for member in ("parent", "other", "child", "pet"):
        hass.states.async_set(f"person.{member}", "home")
    parent = await add_entry(
        hass, "person.parent", {CONF_CHILDREN: ["person.child"], CONF_PETS: ["person.pet"]}
    )
    await add_entry(hass, "person.other", {CONF_CHILDREN: ["person.child"]})
    assert members(hass, "parent_children") == {"person.child"}
    assert members(hass, "parent_pets") == {"person.pet"}
    assert members(hass, "other_children") == {"person.child"}
    assert members(hass, "other_pets") == set()
    registry = er.async_get(hass)
    device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, "person.parent")}
    )
    for name in ("parent_children", "parent_pets"):
        registered = registry.async_get(f"group.{name}")
        assert registered.config_entry_id == parent.entry_id
        assert registered.device_id == device.id

    hass.config_entries.async_update_entry(parent, options={CONF_PETS: ["person.child"]})
    await hass.async_block_till_done()
    assert members(hass, "parent_children") == set()
    assert members(hass, "parent_pets") == {"person.child"}
    assert members(hass, "other_children") == {"person.child"}
    assert await hass.config_entries.async_reload(parent.entry_id)
    await hass.async_block_till_done()
    assert members(hass, "parent_children") == set()
    assert members(hass, "parent_pets") == {"person.child"}
    assert await hass.config_entries.async_unload(parent.entry_id)
    assert hass.states.get("group.parent_children") is None or hass.states.is_state(
        "group.parent_children", "unavailable"
    )
    assert members(hass, "other_children") == {"person.child"}


async def test_person_groups_do_not_overwrite_existing_entities(hass):
    hass.states.async_set("person.parent", "home")
    hass.states.async_set("group.parent_children", "on", {"entity_id": ["person.other"]})
    await add_entry(hass, "person.parent")
    assert members(hass, "parent_children") == {"person.other"}
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "group", "group", "family:person.parent:children"
    )
    assert entity_id != "group.parent_children"
    assert hass.states.get(entity_id).attributes["entity_id"] == ()


async def test_person_group_customization_and_disable_survive_reload(hass):
    for member in ("parent", "child"):
        hass.states.async_set(f"person.{member}", "home")
    entry = await add_entry(hass, "person.parent")
    registry = er.async_get(hass)
    registry.async_update_entity(
        "group.parent_children", new_entity_id="group.custom_children"
    )
    registry.async_update_entity(
        "group.parent_pets", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options={CONF_CHILDREN: ["person.child"]})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert members(hass, "custom_children") == {"person.child"}
    assert registry.async_get("group.parent_pets").disabled_by == er.RegistryEntryDisabler.USER
    assert hass.states.get("group.parent_pets") is None


async def test_person_calendar_group_tracks_configuration(hass):
    hass.states.async_set("person.parent", "home")
    entry = await add_entry(hass, "person.parent")
    registry = er.async_get(hass)
    assert hass.states.get("group.parent_calendars") is None
    assert registry.async_get("group.parent_calendars") is None

    hass.config_entries.async_update_entry(
        entry, options={CONF_CALENDARS: ["calendar.home", "calendar.work"]}
    )
    await hass.async_block_till_done()
    assert members(hass, "parent_calendars") == {"calendar.home", "calendar.work"}
    registered = registry.async_get("group.parent_calendars")
    device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, "person.parent")}
    )
    assert registered.config_entry_id == entry.entry_id
    assert registered.device_id == device.id
    registry.async_update_entity(
        registered.entity_id, new_entity_id="group.custom_calendars"
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert members(hass, "custom_calendars") == {"calendar.home", "calendar.work"}

    hass.config_entries.async_update_entry(entry, options={CONF_CALENDARS: ["calendar.home"]})
    await hass.async_block_till_done()
    assert members(hass, "custom_calendars") == {"calendar.home"}
    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    assert registry.async_get("group.custom_calendars") is None
    assert hass.states.get("group.custom_calendars") is None


async def test_disabled_calendar_group_can_be_cleared(hass):
    hass.states.async_set("person.parent", "home")
    entry = await add_entry(
        hass, "person.parent", {CONF_CALENDARS: ["calendar.home"]}
    )
    registry = er.async_get(hass)
    registry.async_update_entity(
        "group.parent_calendars", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("group.parent_calendars") is None
    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    assert registry.async_get("group.parent_calendars") is None
