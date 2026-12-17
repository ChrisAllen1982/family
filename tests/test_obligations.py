"""Test obligation calendar storage."""

from datetime import date, datetime
from pathlib import Path

import pytest
import voluptuous as vol
import yaml

from custom_components.family.obligations import ObligationsCalendar
from custom_components.family.const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN
from custom_components.family.services import OBLIGATION_SCHEMA
from homeassistant.helpers import selector
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry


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
    """Create a visible Home Assistant calendar entity for each family member."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CHILDREN: [], CONF_PETS: []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    calendar_entity = hass.states.get("calendar.chris_obligations")
    assert calendar_entity is not None
    assert calendar_entity.name == "Chris obligations"


async def test_timed_obligation_action_and_calendar_overlap(hass):
    """Preserve the interval and include it in overlapping calendar queries."""
    hass.states.async_set("person.chris", "home")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Chris",
        data={CONF_PERSON: "person.chris"},
        options={CONF_CHILDREN: [], CONF_PETS: []},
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
