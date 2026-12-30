"""Test obligation calendar storage."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import voluptuous as vol
import yaml

from custom_components.family.obligations import ObligationsCalendar
from custom_components.family.const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    CONF_TOGETHER_DISTANCE,
    DATA_OBLIGATIONS,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)
from custom_components.family.services import OBLIGATION_SCHEMA
from homeassistant.components.calendar import DATA_COMPONENT as CALENDAR_COMPONENT
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)


def test_add_and_clear_obligations_inclusive():
    """Clear an inclusive range while preserving dates outside it."""
    calendar = ObligationsCalendar()
    calendar.add("2026-01-01", "School")
    calendar.add(date(2026, 1, 2), "Dentist")
    calendar.add(date(2026, 1, 3), "Training")
    calendar.add(date(2026, 1, 4), "Practice")

    assert calendar.clear_obligations("2026-01-02", "2026-01-03") == 2
    assert calendar.get() == {
        date(2026, 1, 1): ["School"],
        date(2026, 1, 4): ["Practice"],
    }


async def test_family_member_has_obligations_calendar_entity(hass):
    """Create an obligations calendar for a member with a configured calendar."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CHILDREN: [], CONF_PETS: [], CONF_CALENDARS: ["calendar.chris"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    calendar_entity = hass.states.get("calendar.chris_obligations")
    assert calendar_entity is not None
    assert calendar_entity.name == "Chris obligations"
    assert calendar_entity.attributes[CONF_PERSON] == "person.chris"


async def test_remove_stale_obligation_calendar_on_setup(hass):
    """Remove a previously registered calendar when the member has no calendars."""
    hass.states.async_set("person.chris", "home")
    member = MockConfigEntry(
        domain=DOMAIN, title="Chris", data={CONF_PERSON: "person.chris"}
    )
    settings = MockConfigEntry(
        domain=DOMAIN,
        title="Family settings",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_SETTINGS},
        options={CONF_TOGETHER_DISTANCE: 50},
    )
    member.add_to_hass(hass)
    settings.add_to_hass(hass)
    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "calendar",
        DOMAIN,
        "obligations:person.chris",
        config_entry=settings,
        suggested_object_id="renamed_old_obligations",
    )
    assert await hass.config_entries.async_setup(member.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(stale.entity_id) is None
    assert hass.states.get(stale.entity_id) is None


async def test_timed_obligation_action_and_calendar_overlap(hass):
    """Preserve the interval and include it in overlapping calendar queries."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CHILDREN: [], CONF_PETS: [], CONF_CALENDARS: ["calendar.chris"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    data = {
        "entity_id": "person.chris",
        "start": "2099-01-01 23:30:00-08:00",
        "end": "2099-01-02 01:00:00-08:00",
        "obligation": "Dentist",
    }
    assert await hass.services.async_call(
        DOMAIN, "add_obligation", data, blocking=True, return_response=True
    ) == {"added": True}
    await hass.async_block_till_done()

    member = hass.states.get("family.chris")
    assert member.attributes["obligations"]["2099-01-01"] == [
        {
            "start": "2099-01-01T23:30:00-08:00",
            "end": "2099-01-02T01:00:00-08:00",
            "summary": "Dentist",
            "obligation_type": "hard",
        }
    ]
    calendar = hass.states.get("calendar.chris_obligations")
    assert calendar.attributes["start_time"] == "2099-01-01 23:30:00"
    assert calendar.attributes["end_time"] == "2099-01-02 01:00:00"

    async def events(start, end):
        response = await hass.services.async_call(
            "calendar",
            "get_events",
            {
                "entity_id": "calendar.chris_obligations",
                "start_date_time": start,
                "end_date_time": end,
            },
            blocking=True,
            return_response=True,
        )
        return response["calendar.chris_obligations"]["events"]

    overlapping = await events(
        "2099-01-02 00:00:00-08:00", "2099-01-02 00:30:00-08:00"
    )
    assert len(overlapping) == 1
    assert overlapping[0]["summary"] == "Dentist"
    assert datetime.fromisoformat(overlapping[0]["start"]) == datetime.fromisoformat(
        data["start"]
    )
    assert datetime.fromisoformat(overlapping[0]["end"]) == datetime.fromisoformat(
        data["end"]
    )
    assert await events(
        "2099-01-02 01:00:00-08:00", "2099-01-02 02:00:00-08:00"
    ) == []

    assert await hass.services.async_call(
        DOMAIN,
        "clear_obligations",
        {
            "entity_id": "person.chris",
            "start_date": "2099-01-01",
            "end_date": "2099-01-01",
        },
        blocking=True,
        return_response=True,
    ) == {"cleared": 1}
    assert await events(
        "2099-01-02 00:00:00-08:00", "2099-01-02 00:30:00-08:00"
    ) == []


async def test_obligation_uid_lookup_and_calendar_state(hass, freezer):
    """Look up distinct obligations and preserve their optional structured data."""
    now = datetime(2026, 12, 18, 12, tzinfo=UTC)
    freezer.move_to(now)
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CALENDARS: ["calendar.chris"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    data = {
        "entity_id": "person.chris",
        "start": (now + timedelta(minutes=5)).isoformat(),
        "end": (now + timedelta(hours=1)).isoformat(),
        "obligation": "Travel",
        "obligation_type": "soft",
        "additional_data": {
            "type": "travel",
            "origin": {"name": "Home", "coordinates": [1, 2]},
            "stops": ["School", "Station"],
            "destination": "Work",
        },
    }
    for _ in range(2):
        await hass.services.async_call(
            DOMAIN, "add_obligation", data, blocking=True, return_response=True
        )
    await hass.async_block_till_done()
    stored = hass.data[DOMAIN][DATA_OBLIGATIONS]["person.chris"].get()[now.date()]
    first_uid, second_uid = (item.uid for item in stored)
    assert first_uid != second_uid
    assert hass.states.get("calendar.chris_obligations").attributes["uid"] == first_uid

    calendar = hass.data[CALENDAR_COMPONENT].get_entity("calendar.chris_obligations")
    events = await calendar.async_get_events(hass, now, now + timedelta(hours=2))
    assert [event.as_dict()["uid"] for event in events] == [first_uid, second_uid]

    freezer.move_to(now + timedelta(minutes=5))
    async_fire_time_changed(hass, now + timedelta(minutes=5))
    await hass.async_block_till_done()
    state = hass.states.get("calendar.chris_obligations")
    assert state.state == "on"
    assert state.attributes["uid"] == first_uid

    async def lookup(uid):
        return await hass.services.async_call(
            DOMAIN,
            "get_obligation",
            {"uid": uid},
            blocking=True,
            return_response=True,
        )

    details = await lookup(first_uid)
    assert details == {
        "uid": first_uid,
        "entity_id": "person.chris",
        "start": stored[0].start.isoformat(),
        "end": stored[0].end.isoformat(),
        "summary": "Travel",
        "obligation_type": "soft",
        "additional_data": data["additional_data"],
    }
    details["additional_data"]["stops"].append("Modified")
    assert (await lookup(second_uid))["additional_data"] == data["additional_data"]
    assert (await lookup(first_uid))["additional_data"] == data["additional_data"]
    with pytest.raises(ServiceValidationError, match="not found"):
        await lookup("unknown")

    await hass.services.async_call(
        DOMAIN,
        "clear_obligations",
        {
            "entity_id": "person.chris",
            "start_date": now.date().isoformat(),
            "end_date": now.date().isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("calendar.chris_obligations").attributes["uid"] is None
    with pytest.raises(ServiceValidationError, match="not found"):
        await lookup(first_uid)

    legacy = hass.data[DOMAIN][DATA_OBLIGATIONS]["person.chris"]
    legacy.add(now.date(), "Legacy")
    legacy_uid = f"person.chris:{now.date().isoformat()}:Legacy"
    assert (await lookup(legacy_uid))["additional_data"] == {}
    legacy.add(now.date(), "Legacy")
    with pytest.raises(ServiceValidationError, match="ambiguous"):
        await lookup(legacy_uid)


def test_obligation_additional_data_validation():
    """Only accept a mapping for optional additional data."""
    data = {
        "entity_id": "person.chris",
        "start": "2099-01-01 09:00:00",
        "end": "2099-01-01 10:00:00",
        "obligation": "Test",
    }
    assert OBLIGATION_SCHEMA(data)["additional_data"] == {}
    with pytest.raises(vol.Invalid):
        OBLIGATION_SCHEMA({**data, "additional_data": ["not", "a", "mapping"]})


def test_obligation_additional_data_is_copied():
    """Later changes to the caller's data do not change the stored obligation."""
    calendar = ObligationsCalendar()
    data = {"stops": [{"name": "School"}]}
    start = datetime(2099, 1, 1, 9, tzinfo=UTC)
    calendar.add_obligation(start, start + timedelta(hours=1), "Travel", "hard", data)
    data["stops"][0]["name"] = "Station"
    obligation = next(iter(calendar.get().values()))[0]
    assert obligation.additional_data == {"stops": [{"name": "School"}]}


def test_naive_obligation_times_use_local_timezone():
    """Interpret date-time picker values in Home Assistant's local timezone."""
    data = OBLIGATION_SCHEMA(
        {
            "entity_id": "person.chris",
            "start": "2099-01-01 09:00:00",
            "end": "2099-01-01 10:00:00",
            "obligation": "Test",
        }
    )
    assert data["start"] == dt_util.as_local(datetime(2099, 1, 1, 9))
    assert data["end"] == dt_util.as_local(datetime(2099, 1, 1, 10))


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2099-01-01", "2099-01-02 10:00:00"),
        ("2099-01-01 10:00:00", "2099-01-01 10:00:00"),
        ("2099-01-01 10:00:00+00:00", "2099-01-01 10:30:00+01:00"),
    ],
)
async def test_add_obligation_rejects_invalid_interval(hass, start, end):
    """Reject date-only values and nonpositive intervals, including offsets."""
    assert await async_setup_component(hass, DOMAIN, {})
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "add_obligation",
            {
                "entity_id": "person.chris",
                "start": start,
                "end": end,
                "obligation": "Test",
            },
            blocking=True,
            return_response=True,
        )


def test_add_obligation_datetime_selectors():
    """Expose start and end as date-time selectors in the action UI."""
    services = Path(__file__).parents[1] / "custom_components/family/services.yaml"
    fields = yaml.safe_load(services.read_text())["add_obligation"]["fields"]
    assert isinstance(
        selector.selector(fields["start"]["selector"]), selector.DateTimeSelector
    )
    assert isinstance(
        selector.selector(fields["end"]["selector"]), selector.DateTimeSelector
    )
    assert fields["obligation_type"]["default"] == "hard"
    assert isinstance(
        selector.selector(fields["obligation_type"]["selector"]),
        selector.SelectSelector,
    )


async def test_next_obligation_sensors(hass, freezer):
    """Track all obligations and hard obligations separately."""
    now = datetime(2026, 12, 18, 12, tzinfo=UTC)
    freezer.move_to(now)
    hass.states.async_set("person.chris", "home")
    hass.states.async_set("person.child", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={
            CONF_CHILDREN: ["person.child"],
            CONF_PETS: [],
            CONF_CALENDARS: ["calendar.chris"],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    child_entry = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_PERSON) == "person.child"
    )
    hass.config_entries.async_update_entry(
        child_entry, options={CONF_CALENDARS: ["calendar.child"]}
    )
    await hass.async_block_till_done()

    def value(entity_id):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["device_class"] == "timestamp"
        return state.state

    hard = "sensor.chris_next_hard_obligation"
    next_obligation = "sensor.chris_next_obligation"
    assert value(hard) == "unknown"
    assert value(next_obligation) == "unknown"
    assert value("sensor.child_next_hard_obligation") == "unknown"
    assert hass.states.get("sensor.chris_next_soft_obligation") is None

    async def add(start, end, kind=None, person="person.chris"):
        data = {
            "entity_id": person,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "obligation": "Event",
        }
        if kind is not None:
            data["obligation_type"] = kind
        await hass.services.async_call(
            DOMAIN, "add_obligation", data, blocking=True, return_response=True
        )

    await add(now - timedelta(hours=2), now - timedelta(hours=1))
    await add(now + timedelta(hours=3), now + timedelta(hours=4))
    await add(now - timedelta(hours=1), now + timedelta(hours=1))
    await add(now + timedelta(hours=2), now + timedelta(hours=3), "soft")
    await add(now, now + timedelta(hours=4), "soft", "person.child")
    assert datetime.fromisoformat(value(hard)) == now - timedelta(hours=1)
    assert datetime.fromisoformat(value(next_obligation)) == now - timedelta(hours=1)
    assert datetime.fromisoformat(value("sensor.child_next_obligation")) == now
    assert hass.states.get("family.chris").attributes["obligations"]["2026-12-18"][
        -1
    ]["obligation_type"] == "soft"

    freezer.move_to(now + timedelta(hours=1))
    async_fire_time_changed(hass, now + timedelta(hours=1))
    await hass.async_block_till_done()
    assert datetime.fromisoformat(value(hard)) == now + timedelta(hours=3)
    assert datetime.fromisoformat(value(next_obligation)) == now + timedelta(hours=2)

    freezer.move_to(now + timedelta(hours=3))
    async_fire_time_changed(hass, now + timedelta(hours=3))
    await hass.async_block_till_done()
    assert datetime.fromisoformat(value(next_obligation)) == now + timedelta(hours=3)

    await hass.services.async_call(
        DOMAIN,
        "clear_obligations",
        {
            "entity_id": "person.chris",
            "start_date": "2026-12-18",
            "end_date": "2026-12-18",
        },
        blocking=True,
        return_response=True,
    )
    assert value(hard) == "unknown"
    assert value(next_obligation) == "unknown"
    assert datetime.fromisoformat(value("sensor.child_next_obligation")) == now
    await add(now + timedelta(hours=5), now + timedelta(hours=6), "soft")
    assert datetime.fromisoformat(value(next_obligation)) == now + timedelta(hours=5)
    assert value(hard) == "unknown"
    freezer.move_to(now + timedelta(hours=6))
    async_fire_time_changed(hass, now + timedelta(hours=6))
    await hass.async_block_till_done()
    assert value(next_obligation) == "unknown"

    await hass.config_entries.async_remove(child_entry.entry_id)
    hass.config_entries.async_update_entry(
        entry, options={CONF_CHILDREN: [], CONF_PETS: []}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.child_next_hard_obligation") is None
    assert hass.states.get("sensor.child_next_obligation") is None


async def test_obsolete_soft_sensor_is_removed(hass):
    """Remove a previously registered soft-only sensor when settings reload."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CHILDREN: [], CONF_PETS: [], CONF_CALENDARS: ["calendar.chris"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    hard = registry.async_get("sensor.chris_next_hard_obligation")
    assert hard is not None
    legacy = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "next_obligation:person.chris:soft",
        config_entry=hass.config_entries.async_get_entry(hard.config_entry_id),
        suggested_object_id="chris_next_soft_obligation",
    )
    assert await hass.config_entries.async_reload(hard.config_entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(legacy.entity_id) is None
    assert hass.states.get("sensor.chris_next_obligation") is not None
    assert hass.states.get("sensor.chris_next_hard_obligation") is not None


async def test_obligation_sensors_follow_calendar_configuration(hass):
    """Create and remove both sensors as calendars are configured or cleared."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN, title="Chris", data={CONF_PERSON: "person.chris"}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    sensors = ("sensor.chris_next_obligation", "sensor.chris_next_hard_obligation")
    for sensor in sensors:
        assert hass.states.get(sensor) is None
        assert registry.async_get(sensor) is None

    hass.config_entries.async_update_entry(
        entry, options={CONF_CALENDARS: ["calendar.chris"]}
    )
    await hass.async_block_till_done()
    for sensor in sensors:
        assert hass.states.is_state(sensor, "unknown")
        assert registry.async_get(sensor) is not None

    registry.async_update_entity(sensors[0], new_entity_id="sensor.custom_next")
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    for sensor in ("sensor.custom_next", sensors[1]):
        assert hass.states.get(sensor) is None
        assert registry.async_get(sensor) is None

    hass.config_entries.async_update_entry(
        entry, options={CONF_CALENDARS: ["calendar.chris"]}
    )
    await hass.async_block_till_done()
    assert hass.states.is_state("sensor.custom_next", "unknown")
    assert hass.states.is_state(sensors[1], "unknown")


async def test_stale_obligation_sensors_removed_without_calendars(hass):
    """Clean up previously registered sensors, including disabled ones."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN, title="Chris", data={CONF_PERSON: "person.chris"}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    sensors = [
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"next_obligation:person.chris:{kind}",
            config_entry=entry,
            disabled_by=er.RegistryEntryDisabler.USER if kind == "hard" else None,
        )
        for kind in ("hard", "all")
    ]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for sensor in sensors:
        assert registry.async_get(sensor.entity_id) is None
        assert hass.states.get(sensor.entity_id) is None


def test_obligation_type_validation():
    """Default to hard and reject types other than hard or soft."""
    data = {
        "entity_id": "person.chris",
        "start": "2099-01-01 09:00:00",
        "end": "2099-01-01 10:00:00",
        "obligation": "Test",
    }
    assert OBLIGATION_SCHEMA(data)["obligation_type"] == "hard"
    assert OBLIGATION_SCHEMA({**data, "obligation_type": "soft"})["obligation_type"] == "soft"
    with pytest.raises(vol.Invalid):
        OBLIGATION_SCHEMA({**data, "obligation_type": "optional"})
