"""Test family relationship configuration."""

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.family.const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN


async def test_create_edit_and_reload_relationships(hass):
    """Relationships are editable, persistent, and exposed by a sensor."""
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

    sensor = hass.states.get("sensor.parent_family")
    assert sensor is not None
    assert sensor.state == "2"
    assert sensor.attributes[CONF_PERSON] == "person.parent"
    assert sensor.attributes[CONF_CHILDREN] == ["person.child"]
    assert sensor.attributes[CONF_PETS] == ["person.pet"]

    options = await hass.config_entries.options.async_init(entry.entry_id)
    invalid = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_CHILDREN: ["person.parent"]}
    )
    assert invalid["errors"] == {CONF_CHILDREN: "self_reference"}
    hass.states.async_remove("person.parent")
    options = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_PETS: ["person.pet"]}
    )
    assert options["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    sensor = hass.states.get("sensor.parent_family")
    assert sensor is not None
    assert sensor.state == "1"
    assert sensor.attributes[CONF_CHILDREN] == []
    assert sensor.attributes[CONF_PETS] == ["person.pet"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    sensor = hass.states.get("sensor.parent_family")
    assert sensor is not None
    assert sensor.attributes[CONF_CHILDREN] == []
    assert sensor.attributes[CONF_PETS] == ["person.pet"]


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
