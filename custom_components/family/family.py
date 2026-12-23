"""Family entities mirroring Home Assistant person entities."""

import asyncio
import math
from datetime import date, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr, entity_platform, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import location

from .const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_DATE_OF_BIRTH,
    CONF_PERSON,
    CONF_PETS,
    CONF_TOGETHER_DISTANCE,
    DATA_MEMBERS,
    DATA_OBLIGATIONS,
    DOMAIN,
    SIGNAL_DISTANCE_UPDATED,
    SIGNAL_MEMBERS_UPDATED,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .obligations import ObligationType, TimedObligation, configured_obligation_members

UNIQUE_ID_PREFIX = "member:"


def member_device_info(hass: HomeAssistant, member: str) -> DeviceInfo:
    """Identify the device that owns a family member's entities."""
    state = hass.states.get(member)
    name = state.name if state else member.split(".", 1)[1]
    return DeviceInfo(identifiers={(DOMAIN, member)}, name=name)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up family entities for all specified members."""
    manager = FamilyManager(hass, entry, entity_platform.async_get_current_platform())
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_MEMBERS_UPDATED, manager.schedule_update)
    )
    await manager.async_update()


class FamilyManager:
    """Keep family entities in sync with specified members."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, platform: EntityPlatform
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.platform = platform
        self._members: set[str] = set()
        self._lock = asyncio.Lock()

    @callback
    def schedule_update(self) -> None:
        """Schedule reconciliation after membership changes."""
        self.entry.async_create_task(
            self.hass, self.async_update(), "Update family members"
        )

    async def async_update(self) -> None:
        """Add and remove entities to match the current family members."""
        async with self._lock:
            all_members: set[str] = set()
            for entry_members in self.hass.data[DOMAIN][DATA_MEMBERS].values():
                all_members.update(entry_members)
            members = {self.entry.data[CONF_PERSON]} & all_members
            desired_ids = {f"{UNIQUE_ID_PREFIX}{member}" for member in members}
            registry = er.async_get(self.hass)
            for registered in er.async_entries_for_config_entry(
                registry, self.entry.entry_id
            ):
                if (
                    registered.domain == DOMAIN
                    and registered.platform == DOMAIN
                    and registered.unique_id.startswith(UNIQUE_ID_PREFIX)
                    and registered.unique_id not in desired_ids
                ):
                    entity = self.platform.entities.get(registered.entity_id)
                    member = registered.unique_id.removeprefix(UNIQUE_ID_PREFIX)
                    registry.async_remove(registered.entity_id)
                    if entity is not None:
                        await entity.async_remove(force_remove=True)
                    devices = dr.async_get(self.hass)
                    device = devices.async_get_device(identifiers={(DOMAIN, member)})
                    if device is not None:
                        if device.config_entries == {self.entry.entry_id}:
                            devices.async_remove_device(device.id)
                        elif self.entry.entry_id in device.config_entries:
                            devices.async_update_device(
                                device.id, remove_config_entry_id=self.entry.entry_id
                            )
            new_members = members - self._members
            if new_members:
                await self.platform.async_add_entities(
                    [
                        FamilyMember(self.hass, member, all_members)
                        for member in sorted(new_members)
                    ]
                )
            for member in self._members & members:
                entity_id = registry.async_get_entity_id(
                    DOMAIN, DOMAIN, f"{UNIQUE_ID_PREFIX}{member}"
                )
                if entity_id and isinstance(
                    entity := self.platform.entities.get(entity_id), FamilyMember
                ):
                    entity.update_members(all_members)
            self._members = members

    def clear_obligations(
        self,
        member: str,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> int:
        """Clear a family member's obligations in an inclusive date range."""
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(member)
        if calendar is None:
            return 0
        removed = calendar.clear_obligations(start_date, end_date)
        async_dispatcher_send(self.hass, SIGNAL_OBLIGATIONS_UPDATED)
        return removed

    def add_obligation(
        self,
        member: str,
        start: datetime,
        end: datetime,
        obligation: str,
        obligation_type: ObligationType = "hard",
    ) -> None:
        """Add an obligation to a family member's calendar."""
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(member)
        if calendar is None or member not in configured_obligation_members(self.hass):
            raise KeyError(f"No calendars configured for {member}")
        calendar.add_obligation(start, end, obligation, obligation_type)
        async_dispatcher_send(self.hass, SIGNAL_OBLIGATIONS_UPDATED)


def _coordinates(state: State | None) -> tuple[float, float] | None:
    """Return valid coordinates for an available person."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    latitude = state.attributes.get(ATTR_LATITUDE)
    longitude = state.attributes.get(ATTR_LONGITUDE)
    if (
        isinstance(latitude, bool)
        or isinstance(longitude, bool)
        or not isinstance(latitude, (int, float))
        or not isinstance(longitude, (int, float))
        or not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None
    return latitude, longitude


class FamilyMember(Entity):
    """Mirror a person and expose their nearby family members."""

    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, member: str, members: set[str]) -> None:
        """Initialize a family member."""
        self.hass = hass
        self._member = member
        self._members = set(members)
        self._unsub_locations = None
        state = hass.states.get(member)
        self._attr_name = state.name if state else member
        self._attr_unique_id = f"{UNIQUE_ID_PREFIX}{member}"
        self._attr_device_info = member_device_info(hass, member)
        self.entity_id = f"{DOMAIN}.{member.split('.', 1)[1]}"

    def clear_obligations(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> int:
        """Clear this member's obligations in an inclusive date range."""
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(self._member)
        if calendar is None:
            return 0
        removed = calendar.clear_obligations(start_date, end_date)
        async_dispatcher_send(self.hass, SIGNAL_OBLIGATIONS_UPDATED)
        self._update_state()
        if self.hass.states.get(self.entity_id) is not None:
            self.async_write_ha_state()
        return removed

    def add_obligation(
        self,
        start: datetime,
        end: datetime,
        obligation: str,
        obligation_type: ObligationType = "hard",
    ) -> None:
        """Add an obligation to this member's calendar."""
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(self._member)
        if (
            calendar is None
            or self._member not in configured_obligation_members(self.hass)
        ):
            raise KeyError(f"No calendars configured for {self._member}")
        calendar.add_obligation(start, end, obligation, obligation_type)
        async_dispatcher_send(self.hass, SIGNAL_OBLIGATIONS_UPDATED)
        self._update_state()
        if self.hass.states.get(self.entity_id) is not None:
            self.async_write_ha_state()

    @property
    def obligations(self) -> dict[str, list[Any]]:
        """Return this member's obligations keyed by ISO date."""
        calendar = self.hass.data[DOMAIN][DATA_OBLIGATIONS].get(self._member)
        if (
            calendar is None
            or self._member not in configured_obligation_members(self.hass)
        ):
            return {}
        return {
            day.isoformat(): [
                {
                    "start": obligation.start.isoformat(),
                    "end": obligation.end.isoformat(),
                    "summary": obligation.summary,
                    "obligation_type": obligation.obligation_type,
                }
                if isinstance(obligation, TimedObligation)
                else obligation
                for obligation in obligations
            ]
            for day, obligations in calendar.get().items()
        }

    async def async_added_to_hass(self) -> None:
        """Listen for source-person and shared distance changes."""
        await super().async_added_to_hass()
        self._subscribe_locations()
        self.async_on_remove(self._unsubscribe_locations)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_DISTANCE_UPDATED, self._distance_changed
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_OBLIGATIONS_UPDATED, self._obligations_changed
            )
        )
        self._update_state()

    @callback
    def _obligations_changed(self) -> None:
        """Refresh this member's obligations attribute."""
        self._update_state()
        self.async_write_ha_state()

    @callback
    def _unsubscribe_locations(self) -> None:
        if self._unsub_locations is not None:
            self._unsub_locations()
            self._unsub_locations = None

    @callback
    def _subscribe_locations(self) -> None:
        self._unsubscribe_locations()
        self._unsub_locations = async_track_state_change_event(
            self.hass, self._members, self._location_changed
        )

    @callback
    def update_members(self, members: set[str]) -> None:
        """Update the set of members whose locations are observed."""
        if self._members != members:
            self._members = set(members)
            self._subscribe_locations()
        self._distance_changed()

    @callback
    def _location_changed(self, event: Event) -> None:
        self._distance_changed()

    @callback
    def _distance_changed(self) -> None:
        self._update_state()
        self.async_write_ha_state()

    @callback
    def _update_state(self) -> None:
        source = self.hass.states.get(self._member)
        origin = _coordinates(source)
        threshold = self.hass.data[DOMAIN][CONF_TOGETHER_DISTANCE]
        nearby: list[str] = []
        unavailable: list[str] = []
        for other in sorted(self._members - {self._member}):
            coordinates = _coordinates(self.hass.states.get(other))
            distance = (
                location.distance(*origin, *coordinates) if origin and coordinates else None
            )
            if distance is None:
                unavailable.append(other)
            elif distance <= threshold:
                nearby.append(other)
        self._attr_available = source is not None and source.state != STATE_UNAVAILABLE
        self._attr_state = source.state if source else STATE_UNAVAILABLE
        attributes: dict[str, Any] = dict(source.attributes) if source else {}
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if (
                entry.entry_id in self.hass.data[DOMAIN][DATA_MEMBERS]
                and entry.data.get(CONF_PERSON) == self._member
            ):
                attributes.update(
                    {
                        CONF_PERSON: self._member,
                        CONF_CHILDREN: list(entry.options.get(CONF_CHILDREN, [])),
                        CONF_PETS: list(entry.options.get(CONF_PETS, [])),
                        CONF_CALENDARS: list(entry.options.get(CONF_CALENDARS, [])),
                    }
                )
                if dob := entry.options.get(CONF_DATE_OF_BIRTH):
                    attributes[CONF_DATE_OF_BIRTH] = dob
                break
        attributes.update(
            {
                "nearby_family_members": nearby if origin is not None else None,
                "unavailable_family_members": unavailable,
                CONF_TOGETHER_DISTANCE: threshold,
                "obligations": self.obligations,
            }
        )
        self._attr_extra_state_attributes = attributes
