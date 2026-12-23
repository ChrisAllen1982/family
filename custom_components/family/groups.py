"""Maintain groups of family members."""

from datetime import date, datetime
from inspect import signature

from homeassistant.components.group.entity import Group
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CHILDREN,
    CONF_DATE_OF_BIRTH,
    CONF_PERSON,
    CONF_PETS,
    CONF_RESIDENT,
    DATA_MEMBERS,
    DATA_RESIDENCE,
    DOMAIN,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_RESIDENCE_UPDATED,
)

GROUP_NAMES = ("residents", "parents", "children", "pets", "adults", "resident_adults")


def active_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """Return entries currently contributing family members."""
    members = hass.data[DOMAIN][DATA_MEMBERS]
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id in members and entry.data.get(CONF_PERSON)
    ]


def non_pets(hass: HomeAssistant) -> set[str]:
    """Return family members that are not configured as pets."""
    entries = active_entries(hass)
    members = set().union(*hass.data[DOMAIN][DATA_MEMBERS].values())
    pets = {pet for entry in entries for pet in entry.options.get(CONF_PETS, [])}
    return members - pets


def resident_default(hass: HomeAssistant, person: str) -> bool:
    """Return a member's configured initial residence, if available."""
    for entry in active_entries(hass):
        if entry.data[CONF_PERSON] == person:
            return entry.options.get(CONF_RESIDENT, True)
    return True


class FamilyGroups:
    """Own and update the integration's Home Assistant groups."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.groups: dict[str, Group] = {}

    async def async_setup(self) -> None:
        """Create groups without overwriting existing entities."""
        registry = er.async_get(self.hass)
        for name in GROUP_NAMES:
            entity_id = f"group.{name}"
            if self.hass.states.get(entity_id) or registry.async_get(entity_id):
                raise ConfigEntryError(
                    f"Cannot create {entity_id}: an entity with that ID already exists"
                )
        # Home Assistant added a required context parameter to group creation.
        context_kwargs = (
            {"context": None}
            if "context" in signature(Group.async_create_group).parameters
            else {}
        )
        for name in GROUP_NAMES:
            self.groups[name] = await Group.async_create_group(
                self.hass,
                name.title(),
                created_by_service=True,
                entity_ids=[],
                icon=None,
                mode=None,
                object_id=name,
                order=None,
                **context_kwargs,
            )
        self.entry.async_on_unload(
            async_dispatcher_connect(self.hass, SIGNAL_MEMBERS_UPDATED, self.update)
        )
        self.entry.async_on_unload(
            async_dispatcher_connect(self.hass, SIGNAL_RESIDENCE_UPDATED, self.update)
        )
        self.entry.async_on_unload(
            async_track_time_change(
                self.hass, self._midnight, hour=0, minute=0, second=0
            )
        )
        self.update()

    @callback
    def _midnight(self, now: datetime) -> None:
        self.update()

    @callback
    def update(self) -> None:
        """Recompute membership after configuration, switch or date changes."""
        entries = active_entries(self.hass)
        parents = {
            entry.data[CONF_PERSON]
            for entry in entries
            if entry.options.get(CONF_CHILDREN)
        }
        child_members = {
            child for entry in entries for child in entry.options.get(CONF_CHILDREN, [])
        }
        pets = {pet for entry in entries for pet in entry.options.get(CONF_PETS, [])}
        residence = self.hass.data[DOMAIN][DATA_RESIDENCE]
        residents = pets | {
            member
            for member in non_pets(self.hass)
            if residence.get(member, resident_default(self.hass, member))
        }
        today = dt_util.now().date()
        adults = non_pets(self.hass) - child_members
        for entry in entries:
            member = entry.data[CONF_PERSON]
            dob = entry.options.get(CONF_DATE_OF_BIRTH)
            if dob and member in child_members and member not in pets:
                born = date.fromisoformat(dob)
                age = today.year - born.year - (
                    (today.month, today.day) < (born.month, born.day)
                )
                if age >= 16:
                    adults.add(member)
        for name, members in (
            ("parents", parents),
            ("children", child_members),
            ("pets", pets),
            ("residents", residents),
            ("adults", adults),
            ("resident_adults", adults & residents),
        ):
            self.groups[name].async_update_tracked_entity_ids(sorted(members))

    async def async_unload(self) -> None:
        """Remove only the groups created by this integration."""
        for group in self.groups.values():
            await group.async_remove()
