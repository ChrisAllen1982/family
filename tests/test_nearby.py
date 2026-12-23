"""Test family entities and shared settings."""

import pytest

from homeassistant.const import ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import location
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.family.const import (
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    CONF_TOGETHER_DISTANCE,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)


def _set_location(hass, entity_id, latitude, longitude, state="home"):
    hass.states.async_set(
        entity_id, state, {ATTR_LATITUDE: latitude, ATTR_LONGITUDE: longitude}
    )


async def _add_family(hass, person, children=(), pets=()):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=person.split(".")[1].title(),
        data={CONF_PERSON: person},
        options={CONF_CHILDREN: list(children), CONF_PETS: list(pets)},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _nearby(hass, person):
    entity_id = er.async_get(hass).async_get_entity_id(
        DOMAIN, DOMAIN, f"member:{person}"
    )
    return hass.states.get(entity_id) if entity_id else None


def _settings(hass):
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
    ]
    assert len(entries) == 1
    return entries[0]


async def test_nearby_members_include_unrelated_but_exclude_outsiders(hass):
    """Include all explicitly specified members, not every person entity."""
    for person, longitude in (
        ("chris", 0),
        ("katy", 0),
        ("harry", 0.0004),
        ("fudge", 0.0005),
        ("outsider", 0),
    ):
        _set_location(hass, f"person.{person}", 0, longitude)
    await _add_family(
        hass, "person.chris", children=["person.harry"], pets=["person.fudge"]
    )
    await _add_family(hass, "person.katy")
    sensor = _nearby(hass, "person.katy")
    assert sensor.entity_id == "family.katy"
    assert sensor.state == "home"
    assert sensor.attributes["nearby_family_members"] == ["person.chris", "person.harry"]
    assert _nearby(hass, "person.outsider") is None
    assert _nearby(hass, "person.harry").attributes["nearby_family_members"] == [
        "person.chris",
        "person.fudge",
        "person.katy",
    ]

    _set_location(hass, "person.harry", 0, 0.001)
    await hass.async_block_till_done()
    assert _nearby(hass, "person.katy").attributes["nearby_family_members"] == [
        "person.chris"
    ]


async def test_missing_and_invalid_locations(hass):
    """Unavailable locations do not produce false nearby results."""
    _set_location(hass, "person.parent", 0.0, 0.0)
    _set_location(hass, "person.child", 0.0, 0.0)
    await _add_family(hass, "person.parent", children=["person.child"])
    for latitude, longitude, state in (
        (None, 0, "home"),
        (91, 0, "home"),
        (float("nan"), 0, "home"),
        (0, 0, "unavailable"),
    ):
        _set_location(hass, "person.child", latitude, longitude, state)
        await hass.async_block_till_done()
        child = _nearby(hass, "person.child")
        assert child.state == state
        if state != "unavailable":
            assert child.attributes["nearby_family_members"] is None
        parent = _nearby(hass, "person.parent")
        assert parent.attributes["nearby_family_members"] == []
        assert parent.attributes["unavailable_family_members"] == ["person.child"]
    _set_location(hass, "person.child", 0, 0)
    await hass.async_block_till_done()
    assert _nearby(hass, "person.child").attributes["nearby_family_members"] == [
        "person.parent"
    ]


async def test_shared_distance_updates_all_members_at_boundary(hass):
    """Persist the global setting and include distances at the exact boundary."""
    _set_location(hass, "person.parent", 0, 0)
    _set_location(hass, "person.child", 0, 0.0005)
    await _add_family(hass, "person.parent", children=["person.child"])
    assert _nearby(hass, "person.parent").attributes["nearby_family_members"] == []
    settings = _settings(hass)
    boundary = location.distance(0, 0, 0, 0.0005)
    assert boundary is not None and boundary > 50
    options = await hass.config_entries.options.async_init(settings.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_TOGETHER_DISTANCE: boundary}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert _nearby(hass, "person.parent").attributes["nearby_family_members"] == [
        "person.child"
    ]
    assert _nearby(hass, "person.child").attributes["nearby_family_members"] == [
        "person.parent"
    ]
    assert await hass.config_entries.async_reload(settings.entry_id)
    await hass.async_block_till_done()
    assert _nearby(hass, "person.parent").attributes["nearby_family_members"] == [
        "person.child"
    ]
    assert hass.data[DOMAIN][CONF_TOGETHER_DISTANCE] == boundary


async def test_membership_changes_remove_only_unreferenced_people(hass):
    """Reconcile sensors as relationships and person entries change."""
    for person in ("parent", "child", "pet", "other"):
        _set_location(hass, f"person.{person}", 0, 0)
    entry = await _add_family(
        hass, "person.parent", children=["person.child"], pets=["person.child"]
    )
    other = await _add_family(hass, "person.other", children=["person.child"])
    options = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_PETS: ["person.pet"]}
    )
    await hass.async_block_till_done()
    assert _nearby(hass, "person.child") is not None
    assert len(_nearby(hass, "person.pet").attributes["nearby_family_members"]) == 3

    assert await hass.config_entries.async_remove(other.entry_id) == {
        "require_restart": False
    }
    await hass.async_block_till_done()
    assert _nearby(hass, "person.child") is not None
    assert _nearby(hass, "person.other") is None
    assert _nearby(hass, "person.pet").attributes["nearby_family_members"] == [
        "person.child", "person.parent"
    ]


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
async def test_reject_non_finite_global_distance(hass, value):
    """Do not save an invalid shared distance."""
    _set_location(hass, "person.parent", 0, 0)
    await _add_family(hass, "person.parent")
    settings = _settings(hass)
    options = await hass.config_entries.options.async_init(settings.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_TOGETHER_DISTANCE: value}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOGETHER_DISTANCE: "invalid_distance"}


async def test_family_member_mirrors_person_state_and_attributes(hass):
    """Mirror live person states and attributes while adding family information."""
    hass.states.async_set(
        "person.chris",
        "home",
        {"latitude": 0.0, "longitude": 0.0, "source": "device_tracker.phone"},
    )
    await _add_family(hass, "person.chris")
    member = hass.states.get("family.chris")
    assert member is not None
    assert member.state == "home"
    assert member.attributes["source"] == "device_tracker.phone"
    assert member.attributes["latitude"] == 0.0
    assert member.attributes["nearby_family_members"] == []

    hass.states.async_set(
        "person.chris", "work", {"source": "device_tracker.other", "user_id": "abc"}
    )
    await hass.async_block_till_done()
    member = hass.states.get("family.chris")
    assert member.state == "work"
    assert member.attributes["source"] == "device_tracker.other"
    assert member.attributes["user_id"] == "abc"
    assert "latitude" not in member.attributes
    assert member.attributes["nearby_family_members"] is None

    hass.states.async_remove("person.chris")
    await hass.async_block_till_done()
    assert hass.states.get("family.chris").state == "unavailable"
