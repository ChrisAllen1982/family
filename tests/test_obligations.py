"""Test obligation calendar storage."""

from datetime import date

from custom_components.family.obligations import ObligationsCalendar
from custom_components.family.const import CONF_CHILDREN, CONF_PERSON, CONF_PETS, DOMAIN
from pytest_homeassistant_custom_component.common import MockConfigEntry


def test_add_and_clear_obligations_inclusive():
    """Clear an inclusive range while preserving dates outside it."""
    calendar = ObligationsCalendar()
    calendar.add_obligation("2026-01-01", "School")
    calendar.add_obligation(date(2026, 1, 2), "Dentist")
    calendar.add_obligation(date(2026, 1, 3), "Training")
    calendar.add_obligation(date(2026, 1, 4), "Practice")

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
