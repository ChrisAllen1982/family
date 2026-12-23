"""Maintain groups of family members."""

import asyncio
from datetime import date, datetime

from homeassistant.components.group.entity import Group, async_get_component
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CALENDARS,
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


class MemberGroups:
    """Own groups for a person's Family entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.groups: dict[str, Group] = {}
        self._lock = asyncio.Lock()
        self._unloading = False

    async def async_setup(self) -> None:
        self.entry.async_on_unload(
            async_dispatcher_connect(self.hass, SIGNAL_MEMBERS_UPDATED, self.schedule_update)
        )
        await self.async_update()

    @callback
    def schedule_update(self) -> None:
        """Schedule group reconciliation when configuration changes."""
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update family member groups"
        )

    async def async_update(self) -> None:
        """Create, remove, and update the member's groups."""
        async with self._lock:
            if self._unloading:
                return
            await self._async_update_groups()

    async def _async_update_groups(self) -> None:
        member = self.entry.data[CONF_PERSON]
        state = self.hass.states.get(member)
        person_name = state.name if state else member.split(".", 1)[1]
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={(DOMAIN, member)},
            name=person_name,
        )
        registry = er.async_get(self.hass)
        suffix = member.split(".", 1)[1]
        for kind in (CONF_CHILDREN, CONF_PETS, CONF_CALENDARS):
            unique_id = f"family:{member}:{kind}"
            if kind == CONF_CALENDARS and not self.entry.options.get(kind):
                group = self.groups.pop(kind, None)
                entity_id = registry.async_get_entity_id("group", "group", unique_id)
                if entity_id:
                    registry.async_remove(entity_id)
                if group:
                    await group.async_remove()
                continue
            if group := self.groups.get(kind):
                group.async_update_tracked_entity_ids(
                    sorted(self.entry.options.get(kind, []))
                )
                continue
            registered = registry.async_get_or_create(
                "group",
                "group",
                unique_id,
                config_entry=self.entry,
                device_id=device.id,
                suggested_object_id=f"{suffix}_{kind}",
            )
            if registered.disabled_by:
                continue
            group = Group.async_create_group_entity(
                self.hass,
                f"{person_name} {kind}",
                created_by_service=True,
                entity_ids=self.entry.options.get(kind, []),
                icon=None,
                mode=None,
                object_id=f"{suffix}_{kind}",
                order=None,
            )
            group._attr_unique_id = registered.unique_id
            group.entity_id = registered.entity_id
            await async_get_component(self.hass).async_add_entities([group])
            registry.async_update_entity(
                group.entity_id, config_entry_id=self.entry.entry_id, device_id=device.id
            )
            self.groups[kind] = group
            group.async_update_tracked_entity_ids(
                sorted(self.entry.options.get(kind, []))
            )

    async def async_unload(self) -> None:
        """Remove the groups belonging to this entry."""
        async with self._lock:
            self._unloading = True
            for group in self.groups.values():
                await group.async_remove()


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
            registered = registry.async_get(entity_id)
            owned = registered and (registered.platform, registered.unique_id) == (
                "group", f"family:{name}"
            )
            state = self.hass.states.get(entity_id)
            if (state and (not owned or state.state != STATE_UNAVAILABLE)) or (
                registered and not owned
            ):
                raise ConfigEntryError(
                    f"Cannot create {entity_id}: an entity with that ID already exists"
                )
        for name in GROUP_NAMES:
            registered_id = registry.async_get_entity_id(
                "group", "group", f"family:{name}"
            )
            registered = registry.async_get(registered_id) if registered_id else None
            if registered and registered.disabled_by:
                continue
            group = Group.async_create_group_entity(
                self.hass,
                name.title(),
                created_by_service=True,
                entity_ids=[],
                icon=None,
                mode=None,
                object_id=name,
                order=None,
            )
            group._attr_unique_id = f"family:{name}"
            if registered_id:
                group.entity_id = registered_id
            await async_get_component(self.hass).async_add_entities([group])
            registry.async_update_entity(
                group.entity_id, config_entry_id=self.entry.entry_id
            )
            self.groups[name] = group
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
        residents = {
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
            if group := self.groups.get(name):
                group.async_update_tracked_entity_ids(sorted(members))

    async def async_unload(self) -> None:
        """Remove only the groups created by this integration."""
        for group in self.groups.values():
            await group.async_remove()
