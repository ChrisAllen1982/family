"""Tests for querying family member calendar events."""

from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol

from homeassistant.components.calendar import DATA_COMPONENT, CalendarEntity, CalendarEvent
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.family.const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    DATA_OBLIGATIONS,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
)


class EventCalendar(CalendarEntity):
    """Calendar with real Home Assistant service handling."""

    _attr_should_poll = False

    def __init__(self, entity_id, events):
        self.entity_id = entity_id
        self._attr_unique_id = entity_id
        self.events = events

    @property
    def event(self):
        return None

    async def async_get_events(self, hass, start_date, end_date):
        return [
            event
            for event in self.events
            if dt_util.as_utc(event.start_datetime_local) < dt_util.as_utc(end_date)
            and dt_util.as_utc(event.end_datetime_local) > dt_util.as_utc(start_date)
        ]


async def setup_family(hass, options):
    hass.states.async_set("person.parent", "home")
    hass.states.async_set("person.child", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Parent",
        data={CONF_PERSON: "person.parent"},
        options=options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def configure_member_calendar(hass, member, entry=None):
    """Configure an empty real calendar for one family member."""
    calendar_id = f"calendar.{member.split('.')[1]}_source"
    await hass.data[DATA_COMPONENT].async_add_entities([EventCalendar(calendar_id, [])])
    if entry is None:
        entry = next(
            (item for item in hass.config_entries.async_entries(DOMAIN)
             if item.data.get(CONF_PERSON) == member),
            None,
        )
        if entry is None:
            entry = MockConfigEntry(
                domain=DOMAIN, title=member, data={CONF_PERSON: member}
            )
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_CALENDARS: [calendar_id]}
    )
    await hass.async_block_till_done()
    return entry


async def query(hass, **values):
    return await hass.services.async_call(
        DOMAIN,
        "get_member_events",
        {
            "entity_id": "person.parent",
            "start": "2099-01-02 00:00:00-08:00",
            "end": "2099-01-03 00:00:00-08:00",
            "include_obligations": False,
            **values,
        },
        blocking=True,
        return_response=True,
    )


async def test_member_events_merge_calendars_and_obligations(hass):
    entry = await setup_family(
        hass, {CONF_CALENDARS: ["calendar.work", "calendar.home"]}
    )
    tz = dt_util.DEFAULT_TIME_ZONE
    work = EventCalendar(
        "calendar.work",
        [
            CalendarEvent(
                start=datetime(2099, 1, 2, 10, tzinfo=tz),
                end=datetime(2099, 1, 2, 11, tzinfo=tz),
                summary="Work",
                description="Meeting",
            )
        ],
    )
    home = EventCalendar(
        "calendar.home",
        [
            CalendarEvent(
                start=date(2099, 1, 2), end=date(2099, 1, 3), summary="All day"
            ),
            CalendarEvent(
                start=datetime(2099, 1, 3, 0, tzinfo=tz),
                end=datetime(2099, 1, 3, 1, tzinfo=tz),
                summary="Outside",
            ),
        ],
    )
    await hass.data[DATA_COMPONENT].async_add_entities([work, home])
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": "2099-01-01 23:30:00-08:00",
            "end": "2099-01-02 01:00:00-08:00",
            "obligation": "Overnight",
            "obligation_type": "soft",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    without = (await query(hass))["events"]
    assert [event["summary"] for event in without] == ["All day", "Work"]
    assert without[0]["start"] == "2099-01-02"
    assert without[1]["description"] == "Meeting"
    assert without[1]["calendar"] == "calendar.work"

    with_obligations = (await query(hass, include_obligations=True))["events"]
    assert [event["summary"] for event in with_obligations] == [
        "Overnight",
        "All day",
        "Work",
    ]
    assert with_obligations[0]["calendar"] == "calendar.parent_obligations"

    data = {
        "entity_id": "person.parent",
        "start": "2099-01-02 00:00:00-08:00",
        "duration": {"hours": 24},
        "include_obligations": True,
    }
    assert await hass.services.async_call(
        DOMAIN, "get_member_events", data, blocking=True, return_response=True
    ) == {"events": with_obligations}

    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_CALENDARS: [
                "calendar.work",
                "calendar.home",
                "calendar.parent_obligations",
            ]
        },
    )
    await hass.async_block_till_done()
    assert (await query(hass))["events"] == without
    assert (await query(hass, include_obligations=True))["events"] == with_obligations
    work.async_get_events = AsyncMock(side_effect=HomeAssistantError("Calendar failed"))
    with pytest.raises(HomeAssistantError, match="Calendar failed"):
        await query(hass)


async def test_scheduled_home_events_boundaries_and_obligations(hass, freezer):
    """Track all overlapping events, their boundaries, and locationless obligations."""
    freezer.move_to("2026-01-02T12:00:00+00:00")
    now = dt_util.utcnow()
    await setup_family(hass, {CONF_CALENDARS: ["calendar.work", "calendar.other"]})
    work = EventCalendar(
        "calendar.work",
        [
            CalendarEvent(
                start=now + timedelta(minutes=1),
                end=now + timedelta(minutes=4),
                summary="Work",
                location="Office",
            ),
            CalendarEvent(
                start=now + timedelta(minutes=2),
                end=now + timedelta(minutes=3),
                summary="Remote",
            ),
        ],
    )
    other = EventCalendar("calendar.other", [])
    await hass.data[DATA_COMPONENT].async_add_entities([work, other])
    await hass.async_block_till_done()
    sensor = "binary_sensor.parent_scheduled_home"
    assert hass.states.is_state(sensor, "on")
    assert hass.states.get(sensor).attributes["device_class"] == "occupancy"
    assert hass.states.get(sensor).attributes["events"] == []

    freezer.move_to(now + timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "off")
    events = hass.states.get(sensor).attributes["events"]
    assert [(event["calendar"], event["summary"], event["location"]) for event in events] == [
        ("calendar.work", "Work", "Office")
    ]

    freezer.move_to(now + timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")
    assert hass.states.get(sensor).attributes["events"] == []

    freezer.move_to(now + timedelta(minutes=3))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "off")
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": (now + timedelta(minutes=2)).isoformat(),
            "end": (now + timedelta(minutes=5)).isoformat(),
            "obligation": "Locationless obligation",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")
    await hass.services.async_call(
        DOMAIN,
        "clear_obligations",
        {
            "entity_id": "person.parent",
            "start_date": "2026-01-02",
            "end_date": "2026-01-02",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "off")
    freezer.move_to(now + timedelta(minutes=4))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")


async def test_scheduled_home_residency_configuration_and_failure(hass):
    """Create the sensor only for residents and do not conceal calendar failures."""
    entry = await setup_family(hass, {})
    sensor = "binary_sensor.parent_scheduled_home"
    assert hass.states.is_state(sensor, "on")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.parent_resident"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(sensor) is None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.parent_resident"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")

    await configure_member_calendar(hass, "person.parent", entry)
    assert hass.states.is_state(sensor, "on")
    calendar = hass.data[DATA_COMPONENT].get_entity("calendar.parent_source")
    calendar.async_get_events = AsyncMock(side_effect=HomeAssistantError("Calendar failed"))
    hass.states.async_set("calendar.parent_source", "on", {"message": "changed"})
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, STATE_UNAVAILABLE)
    calendar.async_get_events = AsyncMock(return_value=[])
    hass.states.async_set("calendar.parent_source", "off", {"message": "recovered"})
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")

    hass.config_entries.async_update_entry(entry, options={CONF_PETS: ["person.parent"]})
    await hass.async_block_till_done()
    assert hass.states.get(sensor) is None


async def test_scheduled_home_multiple_calendars_and_all_day_events(hass, freezer):
    """Include every active located event and treat blank locations as home."""
    freezer.move_to("2026-01-02T12:00:00+00:00")
    now = dt_util.utcnow()
    await setup_family(hass, {CONF_CALENDARS: ["calendar.work", "calendar.other"]})
    work = EventCalendar(
        "calendar.work",
        [
            CalendarEvent(
                start=date(2026, 1, 2),
                end=date(2026, 1, 3),
                summary="All day away",
                location="Office",
            )
        ],
    )
    other = EventCalendar(
        "calendar.other",
        [
            CalendarEvent(
                start=now - timedelta(hours=1),
                end=now + timedelta(hours=1),
                summary="Another event",
                location="Elsewhere",
            )
        ],
    )
    await hass.data[DATA_COMPONENT].async_add_entities([work, other])
    await hass.async_block_till_done()
    sensor = "binary_sensor.parent_scheduled_home"
    assert hass.states.is_state(sensor, "off")
    assert {
        (event["calendar"], event["summary"])
        for event in hass.states.get(sensor).attributes["events"]
    } == {
        ("calendar.work", "All day away"),
        ("calendar.other", "Another event"),
    }

    other.events[0].location = "  "
    hass.states.async_set("calendar.other", "on", {"message": "changed"})
    await hass.async_block_till_done()
    assert hass.states.is_state(sensor, "on")
    assert hass.states.get(sensor).attributes["events"] == []


async def test_family_scheduled_home_tracks_residents_and_unavailable_sensors(hass, freezer):
    """Aggregate resident sensors, including renamed entities and unavailable sources."""
    freezer.move_to("2026-01-02T12:00:00+00:00")
    now = dt_util.utcnow()
    await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    parent = EventCalendar(
        "calendar.parent_source",
        [
            CalendarEvent(
                start=now - timedelta(hours=1),
                end=now + timedelta(hours=1),
                summary="Away",
                location="Office",
            )
        ],
    )
    child = EventCalendar("calendar.child_source", [])
    await hass.data[DATA_COMPONENT].async_add_entities([parent, child])
    for member in ("parent", "child"):
        entry = next(
            item for item in hass.config_entries.async_entries(DOMAIN)
            if item.data.get(CONF_PERSON) == f"person.{member}"
        )
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_CALENDARS: [f"calendar.{member}_source"]}
        )
    await hass.async_block_till_done()
    group_sensor = "binary_sensor.family_scheduled_home"
    assert hass.states.get(group_sensor).attributes["device_class"] == "occupancy"
    assert set(hass.states.get(group_sensor).attributes["entity_id"]) == {
        "binary_sensor.parent_scheduled_home",
        "binary_sensor.child_scheduled_home",
    }
    assert hass.states.is_state("binary_sensor.parent_scheduled_home", "off")
    assert hass.states.is_state(group_sensor, "on")

    registry = er.async_get(hass)
    registry.async_update_entity(
        "binary_sensor.child_scheduled_home", new_entity_id="binary_sensor.renamed_child_schedule"
    )
    await hass.async_block_till_done()
    child.events = list(parent.events)
    hass.states.async_set("calendar.child_source", "on", {"message": "changed"})
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert hass.states.is_state("binary_sensor.renamed_child_schedule", "off")
    assert hass.states.is_state(group_sensor, "off")
    assert set(hass.states.get(group_sensor).attributes["entity_id"]) == {
        "binary_sensor.parent_scheduled_home",
        "binary_sensor.renamed_child_schedule",
    }

    child.async_get_events = AsyncMock(side_effect=HomeAssistantError("Calendar failed"))
    hass.states.async_set("calendar.child_source", "off", {"message": "failed"})
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert hass.states.is_state(group_sensor, "off")
    parent.events = []
    hass.states.async_set("calendar.parent_source", "on", {"message": "changed"})
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert hass.states.is_state(group_sensor, "on")

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.parent_resident"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(group_sensor, STATE_UNAVAILABLE)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.child_resident"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(group_sensor, STATE_UNAVAILABLE)

    settings = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
    )
    assert await hass.config_entries.async_reload(settings.entry_id)
    await hass.async_block_till_done()
    assert hass.states.is_state(group_sensor, STATE_UNAVAILABLE)


async def test_family_scheduled_home_uses_native_unknown_state(hass):
    """Apply binary-sensor group semantics to unknown and unavailable members."""
    await setup_family(hass, {})
    member = "binary_sensor.parent_scheduled_home"
    group = "binary_sensor.family_scheduled_home"
    hass.states.async_set(member, "unknown")
    await hass.async_block_till_done()
    assert hass.states.is_state(group, "unknown")
    hass.states.async_set(member, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.is_state(group, STATE_UNAVAILABLE)
    hass.states.async_set(member, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(group, "off")


async def test_scheduled_home_replaces_legacy_sensor_entities(hass):
    """Replace old, including renamed, sensor registry entries on startup."""
    hass.states.async_set("person.parent", "home")
    settings = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_SETTINGS},
        options={"together_distance": 50},
    )
    parent = MockConfigEntry(
        domain=DOMAIN, data={CONF_PERSON: "person.parent"}
    )
    settings.add_to_hass(hass)
    parent.add_to_hass(hass)
    registry = er.async_get(hass)
    old_member = registry.async_get_or_create(
        "sensor", DOMAIN, "scheduled_home:person.parent",
        config_entry=parent, suggested_object_id="custom_schedule",
    )
    old_family = registry.async_get_or_create(
        "sensor", DOMAIN, "family_scheduled_home", config_entry=settings,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert await hass.config_entries.async_setup(settings.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get(old_member.entity_id) is None
    assert registry.async_get(old_family.entity_id) is None
    assert hass.states.is_state("binary_sensor.parent_scheduled_home", "on")
    assert hass.states.is_state("binary_sensor.family_scheduled_home", "on")


async def test_linked_member_empty_calendar_and_renamed_obligations(hass):
    await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    await configure_member_calendar(hass, "person.child")
    registry = er.async_get(hass)
    registry.async_update_entity(
        "calendar.child_obligations", new_entity_id="calendar.renamed_obligations"
    )
    await hass.async_block_till_done()
    assert await query(hass, entity_id="person.child", include_obligations=True) == {
        "events": []
    }
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.child",
            "start": "2099-01-02 09:00:00-08:00",
            "end": "2099-01-02 10:00:00-08:00",
            "obligation": "Class",
        },
        blocking=True,
        return_response=True,
    )
    result = await query(hass, entity_id="person.child", include_obligations=True)
    assert result["events"][0]["calendar"] == "calendar.renamed_obligations"
    assert result["events"][0]["summary"] == "Class"
    assert await query(hass, entity_id="person.child") == {"events": []}


async def test_event_query_validation_and_unavailable_sources(hass):
    entry = await setup_family(hass, {CONF_CALENDARS: ["calendar.missing"]})
    with pytest.raises(ServiceValidationError, match="calendar.missing"):
        await query(hass)
    hass.states.async_set("calendar.missing", STATE_UNAVAILABLE)
    with pytest.raises(ServiceValidationError, match="calendar.missing"):
        await query(hass)
    hass.states.async_set("calendar.missing", "off")
    with pytest.raises(HomeAssistantError):
        await query(hass)
    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="not a family member"):
        hass.states.async_set("person.outsider", "home")
        await query(hass, entity_id="person.outsider")
    with pytest.raises(ServiceValidationError):
        await query(hass, entity_id="person.missing")
    with pytest.raises(ServiceValidationError):
        await query(hass, end="2099-01-02 00:00:00-08:00")
    with pytest.raises(vol.Invalid):
        await query(hass, duration={"hours": 1})
    for data in (
        {
            "entity_id": "person.parent",
            "start": "2099-01-02 00:00:00",
            "include_obligations": True,
        },
        {
            "entity_id": "person.parent",
            "start": "2099-01-02 00:00:00",
            "duration": {"hours": -1},
            "include_obligations": True,
        },
    ):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "get_member_events", data, blocking=True, return_response=True
            )
    with pytest.raises(ServiceValidationError, match="end time"):
        await hass.services.async_call(
            DOMAIN,
            "get_member_events",
            {
                "entity_id": "person.parent",
                "start": "2099-01-02 00:00:00",
                "duration": {"seconds": 0},
                "include_obligations": True,
            },
            blocking=True,
            return_response=True,
        )


async def test_duration_across_daylight_saving_transition(hass):
    entry = await setup_family(hass, {})
    await configure_member_calendar(hass, "person.parent", entry)
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": "2026-03-08 03:15:00-07:00",
            "end": "2026-03-08 03:30:00-07:00",
            "obligation": "After transition",
        },
        blocking=True,
        return_response=True,
    )
    response = await hass.services.async_call(
        DOMAIN,
        "get_member_events",
        {
            "entity_id": "person.parent",
            "start": "2026-03-08 01:30:00-08:00",
            "duration": {"hours": 1},
            "include_obligations": True,
        },
        blocking=True,
        return_response=True,
    )
    assert [event["summary"] for event in response["events"]] == ["After transition"]


async def test_query_without_family_does_not_silently_succeed(hass):
    assert await async_setup_component(hass, DOMAIN, {})
    hass.states.async_set("person.unrelated", "home")
    with pytest.raises(ServiceValidationError, match="not a family member"):
        await query(hass, entity_id="person.unrelated")


async def free_time(hass, **values):
    data = {
        "entity_id": "person.parent",
        "start": "2099-01-02 09:00:00-08:00",
        "end": "2099-01-02 17:00:00-08:00",
        "include_obligations": False,
    }
    if "duration" in values:
        data.pop("end")
    data.update(values)
    return await hass.services.async_call(
        DOMAIN, "get_member_free_time", data, blocking=True, return_response=True
    )


def intervals(response):
    return [
        (datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"]))
        for item in response["free_time"]
    ]


def expected(*times):
    return [
        (
            datetime.fromisoformat(f"2099-01-02 {start}:00-08:00"),
            datetime.fromisoformat(f"2099-01-02 {end}:00-08:00"),
        )
        for start, end in times
    ]


async def test_free_time_merges_clips_and_filters_obligations(hass):
    await setup_family(
        hass, {CONF_CALENDARS: ["calendar.work", "calendar.parent_obligations"]}
    )
    events = [
        CalendarEvent(
            start=datetime.fromisoformat(f"2099-01-02 {start}:00-08:00"),
            end=datetime.fromisoformat(f"2099-01-02 {end}:00-08:00"),
            summary="Busy",
        )
        for start, end in (
            ("08:00", "10:00"),
            ("09:30", "11:00"),
            ("12:00", "13:00"),
            ("13:00", "14:00"),
            ("16:00", "18:00"),
        )
    ]
    await hass.data[DATA_COMPONENT].async_add_entities(
        [EventCalendar("calendar.work", events)]
    )
    for kind, start, end in (
        ("hard", "11:15", "11:45"),
        ("soft", "14:00", "15:00"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "add_obligation",
            {
                "entity_id": "person.parent",
                "start": f"2099-01-02 {start}:00-08:00",
                "end": f"2099-01-02 {end}:00-08:00",
                "obligation": kind,
                "obligation_type": kind,
            },
            blocking=True,
            return_response=True,
        )

    assert intervals(await free_time(hass)) == expected(
        ("11:00", "12:00"), ("14:00", "16:00")
    )
    assert intervals(await free_time(hass, hard_obligations_only=True)) == expected(
        ("11:00", "12:00"), ("14:00", "16:00")
    )
    assert intervals(await free_time(hass, include_obligations=True)) == expected(
        ("11:00", "11:15"), ("11:45", "12:00"), ("15:00", "16:00")
    )
    assert intervals(
        await free_time(
            hass,
            include_obligations=True,
            hard_obligations_only=True,
            duration={"hours": 8},
        )
    ) == expected(("11:00", "11:15"), ("11:45", "12:00"), ("14:00", "16:00"))


async def test_free_time_empty_all_day_and_untyped_obligations(hass):
    await setup_family(hass, {CONF_CALENDARS: ["calendar.home"]})
    calendar = EventCalendar("calendar.home", [])
    await hass.data[DATA_COMPONENT].async_add_entities([calendar])
    assert intervals(await free_time(hass)) == expected(("09:00", "17:00"))

    instant = datetime.fromisoformat("2099-01-02 12:00:00-08:00")
    calendar.events = [CalendarEvent(start=instant, end=instant, summary="Instant")]
    assert intervals(await free_time(hass)) == expected(("09:00", "17:00"))

    calendar.events = [
        CalendarEvent(start=date(2099, 1, 2), end=date(2099, 1, 3), summary="All day")
    ]
    assert await free_time(hass) == {"free_time": []}
    calendar.events = []
    hass.data[DOMAIN][DATA_OBLIGATIONS]["person.parent"].add("2099-01-02", "Legacy")
    assert await free_time(
        hass, include_obligations=True, hard_obligations_only=True
    ) == {"free_time": []}


async def test_free_time_linked_member_with_renamed_obligations_calendar(hass):
    await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    await configure_member_calendar(hass, "person.child")
    er.async_get(hass).async_update_entity(
        "calendar.child_obligations", new_entity_id="calendar.renamed_child"
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.child",
            "start": "2099-01-02 12:00:00-08:00",
            "end": "2099-01-02 13:00:00-08:00",
            "obligation": "Class",
        },
        blocking=True,
        return_response=True,
    )
    assert intervals(
        await free_time(
            hass,
            entity_id="person.child",
            include_obligations=True,
            hard_obligations_only=True,
        )
    ) == expected(("09:00", "12:00"), ("13:00", "17:00"))


async def test_free_time_validates_sources_and_duration(hass):
    await setup_family(hass, {CONF_CALENDARS: ["calendar.missing"]})
    with pytest.raises(ServiceValidationError, match="calendar.missing"):
        await free_time(hass)
    with pytest.raises(ServiceValidationError, match="calendar.missing"):
        await free_time(hass, include_obligations=True, hard_obligations_only=True)
    with pytest.raises(ServiceValidationError, match="not a family member"):
        hass.states.async_set("person.outsider", "home")
        await free_time(hass, entity_id="person.outsider")
    with pytest.raises(ServiceValidationError, match="end time"):
        await free_time(hass, end="2099-01-02 09:00:00-08:00")
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "get_member_free_time",
            {
                "entity_id": "person.parent",
                "start": "2099-01-02 09:00:00-08:00",
                "end": "2099-01-02 10:00:00-08:00",
                "duration": {"hours": 1},
                "include_obligations": False,
            },
            blocking=True,
            return_response=True,
        )


async def test_free_time_daylight_saving_duration(hass):
    entry = await setup_family(hass, {})
    await configure_member_calendar(hass, "person.parent", entry)
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": "2026-03-08 03:00:00-07:00",
            "end": "2026-03-08 03:15:00-07:00",
            "obligation": "Transition",
        },
        blocking=True,
        return_response=True,
    )
    result = await free_time(
        hass,
        start="2026-03-08 01:30:00-08:00",
        duration={"hours": 1},
        include_obligations=True,
        hard_obligations_only=True,
    )
    assert intervals(result) == [
        (
            datetime.fromisoformat("2026-03-08 01:30:00-08:00"),
            datetime.fromisoformat("2026-03-08 03:00:00-07:00"),
        ),
        (
            datetime.fromisoformat("2026-03-08 03:15:00-07:00"),
            datetime.fromisoformat("2026-03-08 03:30:00-07:00"),
        ),
    ]


async def test_family_group_returns_each_members_events_and_free_time(hass):
    entry = await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    await configure_member_calendar(hass, "person.parent", entry)
    await configure_member_calendar(hass, "person.child")
    for member, kind, start, end in (
        ("parent", "hard", "10:00", "11:00"),
        ("child", "soft", "12:00", "13:00"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "add_obligation",
            {
                "entity_id": f"person.{member}",
                "start": f"2099-01-02 {start}:00-08:00",
                "end": f"2099-01-02 {end}:00-08:00",
                "obligation": f"{member} event",
                "obligation_type": kind,
            },
            blocking=True,
            return_response=True,
        )
    group_events = await query(
        hass, entity_id="group.residents", include_obligations=True
    )
    assert group_events == {
        "members": {
            member: await query(hass, entity_id=member, include_obligations=True)
            for member in ("person.child", "person.parent")
        }
    }
    for group, members in (
        ("parents", {"person.parent"}),
        ("children", {"person.child"}),
        ("parent_children", {"person.child"}),
        ("adults", {"person.parent"}),
        ("resident_adults", {"person.parent"}),
    ):
        assert set((await query(hass, entity_id=f"group.{group}"))["members"]) == members
    group_free = await free_time(
        hass,
        entity_id="group.residents",
        include_obligations=True,
        hard_obligations_only=True,
        duration={"hours": 8},
    )
    assert intervals(group_free["members"]["person.parent"]) == expected(
        ("09:00", "10:00"), ("11:00", "17:00")
    )
    assert intervals(group_free["members"]["person.child"]) == expected(("09:00", "17:00"))

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.child_resident"}, blocking=True
    )
    assert set((await query(hass, entity_id="group.residents"))["members"]) == {
        "person.parent"
    }
    assert set((await query(hass, entity_id="group.children"))["members"]) == {
        "person.child"
    }
    assert (await query(hass, entity_id="group.pets")) == {"members": {}}
    assert (await free_time(hass, entity_id="group.pets")) == {"members": {}}
    assert (await free_time(hass, entity_id="group.parent_pets")) == {"members": {}}


async def test_group_query_rejects_non_family_groups_and_partial_failures(hass):
    await setup_family(
        hass, {CONF_CHILDREN: ["person.child"], CONF_CALENDARS: ["calendar.missing"]}
    )
    hass.states.async_set("group.other", "on", {"entity_id": ["person.child"]})
    for action in (query, free_time):
        with pytest.raises(ServiceValidationError, match="not an available Family group"):
            await action(hass, entity_id="group.other")
        with pytest.raises(ServiceValidationError, match="not an available Family group"):
            await action(hass, entity_id="group.missing")
        with pytest.raises(ServiceValidationError, match="calendar.missing"):
            await action(hass, entity_id="group.residents")
        with pytest.raises(ServiceValidationError, match="end time"):
            await action(
                hass, entity_id="group.pets", end="2099-01-01 00:00:00-08:00"
            )
    hass.states.async_set("person.outsider", "home")
    await hass.services.async_call(
        "group",
        "set",
        {
            "object_id": "children",
            "entities": ["person.child", "person.outsider"],
        },
        blocking=True,
    )
    for action in (query, free_time):
        with pytest.raises(ServiceValidationError, match="not a family member"):
            await action(hass, entity_id="group.children")
    await hass.services.async_call(
        "group", "remove", {"object_id": "children"}, blocking=True
    )
    await hass.services.async_call(
        "group",
        "set",
        {"object_id": "children", "entities": ["person.child"]},
        blocking=True,
    )
    for action in (query, free_time):
        with pytest.raises(ServiceValidationError, match="not an available Family group"):
            await action(hass, entity_id="group.children")
    await hass.services.async_call(
        "group", "remove", {"object_id": "children"}, blocking=True
    )


async def test_member_without_calendars_is_free_and_has_no_obligation_calendar(hass):
    await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    registry = er.async_get(hass)
    for member in ("parent", "child"):
        assert registry.async_get_entity_id(
            "calendar", DOMAIN, f"obligations:person.{member}"
        ) is None
        assert hass.states.get(f"calendar.{member}_obligations") is None
        assert await query(
            hass, entity_id=f"person.{member}", include_obligations=True
        ) == {"events": []}
        assert intervals(
            await free_time(
                hass,
                entity_id=f"person.{member}",
                include_obligations=True,
                hard_obligations_only=True,
            )
        ) == expected(("09:00", "17:00"))
    group = await free_time(
        hass,
        entity_id="group.residents",
        include_obligations=True,
        hard_obligations_only=True,
    )
    for result in group["members"].values():
        assert intervals(result) == expected(("09:00", "17:00"))
    with pytest.raises(ServiceValidationError, match="No calendars are configured"):
        await hass.services.async_call(
            DOMAIN,
            "add_obligation",
            {
                "entity_id": "person.parent",
                "start": "2099-01-02 10:00:00-08:00",
                "end": "2099-01-02 11:00:00-08:00",
                "obligation": "Meeting",
            },
            blocking=True,
            return_response=True,
        )


async def test_group_with_mixed_calendar_configuration(hass):
    entry = await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    await configure_member_calendar(hass, "person.parent", entry)
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": "2099-01-02 10:00:00-08:00",
            "end": "2099-01-02 11:00:00-08:00",
            "obligation": "Meeting",
        },
        blocking=True,
        return_response=True,
    )
    result = await free_time(
        hass,
        entity_id="group.residents",
        include_obligations=True,
        hard_obligations_only=True,
    )
    assert intervals(result["members"]["person.parent"]) == expected(
        ("09:00", "10:00"), ("11:00", "17:00")
    )
    assert intervals(result["members"]["person.child"]) == expected(("09:00", "17:00"))


async def test_clear_last_calendar_deletes_obligations_and_renamed_entity(hass):
    entry = await setup_family(hass, {CONF_CHILDREN: ["person.child"]})
    await configure_member_calendar(hass, "person.parent", entry)
    await hass.data[DATA_COMPONENT].async_add_entities(
        [EventCalendar("calendar.second_source", [])]
    )
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_CHILDREN: ["person.child"],
            CONF_CALENDARS: ["calendar.parent_source", "calendar.second_source"],
        },
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "add_obligation",
        {
            "entity_id": "person.parent",
            "start": "2099-01-02 10:00:00-08:00",
            "end": "2099-01-02 11:00:00-08:00",
            "obligation": "Meeting",
        },
        blocking=True,
        return_response=True,
    )
    registry = er.async_get(hass)
    registry.async_update_entity(
        "calendar.parent_obligations", new_entity_id="calendar.renamed_parent"
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("calendar.renamed_parent") is not None
    assert len((await query(hass, include_obligations=True))["events"]) == 1
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_CHILDREN: ["person.child"],
            CONF_CALENDARS: ["calendar.parent_source"],
        },
    )
    await hass.async_block_till_done()
    assert len((await query(hass, include_obligations=True))["events"]) == 1

    hass.config_entries.async_update_entry(
        entry, options={CONF_CHILDREN: ["person.child"], CONF_CALENDARS: []}
    )
    await hass.async_block_till_done()
    assert registry.async_get("calendar.renamed_parent") is None
    assert hass.states.get("calendar.renamed_parent") is None
    assert "person.parent" not in hass.data[DOMAIN][DATA_OBLIGATIONS]
    assert hass.states.get("family.parent").attributes["obligations"] == {}
    assert hass.states.get("sensor.parent_next_obligation") is None
    assert await query(hass, include_obligations=True) == {"events": []}
    assert intervals(
        await free_time(hass, include_obligations=True, hard_obligations_only=True)
    ) == expected(("09:00", "17:00"))

    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_CHILDREN: ["person.child"],
            CONF_CALENDARS: ["calendar.parent_source"],
        },
    )
    await hass.async_block_till_done()
    recreated = registry.async_get_entity_id("calendar", DOMAIN, "obligations:person.parent")
    assert recreated is not None
    assert hass.states.get(recreated) is not None
    assert await query(hass, include_obligations=True) == {"events": []}
