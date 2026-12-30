"""Actions for looking up family relationships."""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import date, datetime
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.group import DATA_COMPONENT as GROUP_COMPONENT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CALENDARS,
    CONF_CHILDREN,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    CONF_PETS,
    DATA_MEMBERS,
    DATA_OBLIGATIONS,
    DOMAIN,
    ENTRY_TYPE_SETTINGS,
    SIGNAL_OBLIGATIONS_UPDATED,
)
from .obligations import (
    TimedObligation,
    configured_obligation_members,
    obligation_interval,
    obligation_uid,
)

LOOKUP_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person")})
_LOGGER = logging.getLogger(__name__)


def _date_value(value: str) -> date:
    """Validate and convert an ISO date used by obligation actions."""
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as err:
        raise vol.Invalid("invalid_date") from err


def _datetime_value(value: str | datetime) -> datetime:
    """Validate a date and time and interpret naive values in local time."""
    if isinstance(value, str) and "T" not in value and " " not in value:
        raise vol.Invalid("A date and time is required")
    return dt_util.as_local(cv.datetime(value))


def _valid_interval(data: dict) -> dict:
    """Require a positive duration."""
    if dt_util.as_utc(data["end"]) <= dt_util.as_utc(data["start"]):
        raise vol.Invalid("The end time must be after the start time")
    return data


OBLIGATION_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person"),
            vol.Required("start"): _datetime_value,
            vol.Required("end"): _datetime_value,
            vol.Required("obligation"): str,
            vol.Optional("obligation_type", default="hard"): vol.In(("hard", "soft")),
            vol.Optional("additional_data", default=dict): dict,
        }
    ),
    _valid_interval,
)

GET_OBLIGATION_SCHEMA = vol.Schema({vol.Required("uid"): cv.string})

CLEAR_OBLIGATIONS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_domain("person"),
        vol.Required("start_date"): _date_value,
        vol.Required("end_date"): _date_value,
    }
)

MEMBER_QUERY_FIELDS = {
    vol.Required(ATTR_ENTITY_ID): vol.Any(
        cv.entity_domain("person"), cv.entity_domain("group")
    ),
    vol.Required("include_obligations"): cv.boolean,
    vol.Required("start"): _datetime_value,
    vol.Exclusive("end", "interval_end"): _datetime_value,
    vol.Exclusive("duration", "interval_end"): vol.All(
        cv.time_period, cv.positive_timedelta
    ),
}
MEMBER_EVENTS_SCHEMA = vol.All(
    vol.Schema(MEMBER_QUERY_FIELDS),
    cv.has_at_least_one_key("end", "duration"),
)
MEMBER_FREE_TIME_SCHEMA = vol.All(
    vol.Schema(
        {
            **MEMBER_QUERY_FIELDS,
            vol.Optional("hard_obligations_only", default=False): cv.boolean,
        }
    ),
    cv.has_at_least_one_key("end", "duration"),
)


def _as_utc(value: date | datetime) -> datetime:
    """Convert a datetime or all-day date to a UTC datetime."""
    if isinstance(value, datetime):
        return dt_util.as_utc(dt_util.as_local(value))
    return dt_util.as_utc(dt_util.start_of_local_day(value))


def _event_time(event: dict, field: str) -> datetime:
    """Convert a calendar event start or end to UTC."""
    value = event[field]
    if parsed := dt_util.parse_datetime(value):
        return _as_utc(parsed)
    parsed_date = dt_util.parse_date(value)
    if parsed_date is None:
        raise HomeAssistantError(f"Invalid calendar event {field}: {value}")
    return _as_utc(parsed_date)


def _event_start(event: dict) -> datetime:
    return _event_time(event, "start")


def _query_interval(data: dict) -> tuple[datetime, datetime]:
    """Return the requested interval in UTC."""
    start = dt_util.as_utc(data["start"])
    end = (
        start + data["duration"]
        if "duration" in data
        else dt_util.as_utc(data["end"])
    )
    if end <= start:
        raise ServiceValidationError("The end time must be after the start time")
    return start, end


async def async_calendar_events(
    hass: HomeAssistant,
    calendars: set[str],
    start: datetime,
    end: datetime,
    context: Context | None = None,
) -> list[dict[str, Any]]:
    """Fetch events from all requested calendars or report an unavailable source."""
    events = []
    for calendar_id in sorted(calendars):
        state = hass.states.get(calendar_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            raise ServiceValidationError(f"Calendar {calendar_id} is unavailable")
        response = await hass.services.async_call(
            "calendar",
            "get_events",
            {
                ATTR_ENTITY_ID: calendar_id,
                "start_date_time": start,
                "end_date_time": end,
            },
            blocking=True,
            return_response=True,
            context=context,
        )
        if response is None or calendar_id not in response:
            raise HomeAssistantError(
                f"Calendar {calendar_id} returned no events response"
            )
        events.extend(
            {**event, "calendar": calendar_id}
            for event in response[calendar_id]["events"]
        )
    events.sort(key=_event_start)
    return events


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register relationship lookup actions."""

    @callback
    def get_relationships(call: ServiceCall) -> ServiceResponse:
        """Return the requested parents or owners."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        parents: dict[str, set[str]] = defaultdict(set)
        owners: dict[str, set[str]] = defaultdict(set)
        for entry in hass.config_entries.async_entries(DOMAIN):
            if (
                entry.state is not ConfigEntryState.LOADED
                or entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SETTINGS
            ):
                continue
            person = entry.data.get(CONF_PERSON)
            if not person:
                _LOGGER.warning(
                    "Skipping Family entry %s because it has no configured person",
                    entry.entry_id,
                )
                continue
            for child in entry.options.get(CONF_CHILDREN, []):
                parents[child].add(person)
            for pet in entry.options.get(CONF_PETS, []):
                owners[pet].add(person)

        if call.service == "get_parents":
            return {"parents": sorted(parents[entity_id])}

        found = set(owners[entity_id])
        pending = list(found)
        while pending:
            person = pending.pop()
            for parent in parents[person] - found:
                found.add(parent)
                pending.append(parent)
        found.discard(entity_id)
        return {"owners": sorted(found)}

    for action in ("get_parents", "get_owners"):
        hass.services.async_register(
            DOMAIN,
            action,
            get_relationships,
            schema=LOOKUP_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )

    async def member_events(call: ServiceCall, member: str) -> dict[str, Any]:
        """Return events from a member's configured calendars."""
        if hass.states.get(member) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": member},
            )
        if not any(
            member in members for members in hass.data[DOMAIN][DATA_MEMBERS].values()
        ):
            raise ServiceValidationError(f"{member} is not a family member")

        start, end = _query_interval(call.data)

        calendars = {
            calendar
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
            and entry.data.get(CONF_PERSON) == member
            for calendar in entry.options.get(CONF_CALENDARS, [])
        }
        if not calendars:
            return {"events": []}
        registry = er.async_get(hass)
        obligations_id = registry.async_get_entity_id(
            "calendar", DOMAIN, f"obligations:{member}"
        )
        if obligations_id:
            if call.data["include_obligations"]:
                calendars.add(obligations_id)
            else:
                calendars.discard(obligations_id)
        elif call.data["include_obligations"]:
            raise ServiceValidationError(
                f"Obligations calendar for {member} is unavailable"
            )

        return {
            "events": await async_calendar_events(
                hass, calendars, start, end, call.context
            )
        }

    async def member_free_time(call: ServiceCall, member: str) -> dict[str, Any]:
        """Return the gaps between a member's busy intervals."""
        response = await member_events(call, member)
        start, end = _query_interval(call.data)
        hard_only = (
            call.data["include_obligations"] and call.data["hard_obligations_only"]
        )
        obligations_id = er.async_get(hass).async_get_entity_id(
            "calendar", DOMAIN, f"obligations:{member}"
        )
        intervals = [
            (_event_time(event, "start"), _event_time(event, "end"))
            for event in response["events"]
            if not (hard_only and event["calendar"] == obligations_id)
        ]
        if hard_only and member in configured_obligation_members(hass):
            calendar = hass.data[DOMAIN][DATA_OBLIGATIONS].get(member)
            if calendar is None:
                raise ServiceValidationError(
                    f"Obligations calendar for {member} is unavailable"
                )
            for day, obligations in calendar.get().items():
                for obligation in obligations:
                    if (
                        isinstance(obligation, TimedObligation)
                        and obligation.obligation_type == "soft"
                    ):
                        continue
                    busy_start, busy_end = obligation_interval(day, obligation)
                    intervals.append((_as_utc(busy_start), _as_utc(busy_end)))

        free_time = []
        cursor = start
        for busy_start, busy_end in sorted(intervals):
            if busy_end < busy_start:
                raise HomeAssistantError("Calendar event ends before it starts")
            if busy_start == busy_end or busy_end <= start or busy_start >= end:
                continue
            busy_start = max(start, busy_start)
            busy_end = min(end, busy_end)
            if busy_start > cursor:
                free_time.append(
                    {
                        "start": dt_util.as_local(cursor).isoformat(),
                        "end": dt_util.as_local(busy_start).isoformat(),
                    }
                )
            cursor = max(cursor, busy_end)
        if cursor < end:
            free_time.append(
                {
                    "start": dt_util.as_local(cursor).isoformat(),
                    "end": dt_util.as_local(end).isoformat(),
                }
            )
        return {"free_time": free_time}

    async def query_members(
        call: ServiceCall,
        query: Callable[[ServiceCall, str], Awaitable[dict[str, Any]]],
    ) -> ServiceResponse:
        """Return a single member's result or results keyed by group member."""
        target = call.data[ATTR_ENTITY_ID]
        if target.startswith("person."):
            return await query(call, target)

        _query_interval(call.data)
        manager = hass.data[DOMAIN].get("groups")
        groups = list(manager.groups.values()) if manager is not None else []
        for member_groups in hass.data[DOMAIN]["member_groups"].values():
            groups.extend(
                group for kind, group in member_groups.groups.items()
                if kind != CONF_CALENDARS
            )
        group = next(
            (group for group in groups if group.entity_id == target), None
        )
        state = hass.states.get(target)
        component = hass.data.get(GROUP_COMPONENT)
        if (
            group is None
            or component is None
            or component.get_entity(target) is not group
            or state is None
            or state.state == STATE_UNAVAILABLE
        ):
            raise ServiceValidationError(f"{target} is not an available Family group")
        results = {}
        for member in sorted(set(group.tracking)):
            results[member] = await query(call, member)
        return {"members": results}

    async def get_member_events(call: ServiceCall) -> ServiceResponse:
        return await query_members(call, member_events)

    async def get_member_free_time(call: ServiceCall) -> ServiceResponse:
        return await query_members(call, member_free_time)

    hass.services.async_register(
        DOMAIN,
        "get_member_events",
        get_member_events,
        schema=MEMBER_EVENTS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    hass.services.async_register(
        DOMAIN,
        "get_member_free_time",
        get_member_free_time,
        schema=MEMBER_FREE_TIME_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    @callback
    def get_obligation(call: ServiceCall) -> ServiceResponse:
        """Look up an obligation by its calendar event UID."""
        uid = call.data["uid"]
        matches = [
            (member, day, obligation)
            for member, calendar in hass.data[DOMAIN][DATA_OBLIGATIONS].items()
            for day, obligations in calendar.get().items()
            for obligation in obligations
            if obligation_uid(member, day, obligation) == uid
        ]
        if not matches:
            raise ServiceValidationError(f"Obligation UID not found: {uid}")
        if len(matches) != 1:
            raise ServiceValidationError(f"Obligation UID is ambiguous: {uid}")
        member, day, obligation = matches[0]
        start, end = obligation_interval(day, obligation)
        return {
            "uid": uid,
            "entity_id": member,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "summary": (
                obligation.summary
                if isinstance(obligation, TimedObligation)
                else str(obligation)
            ),
            "obligation_type": (
                obligation.obligation_type
                if isinstance(obligation, TimedObligation)
                else "hard"
            ),
            "additional_data": (
                deepcopy(obligation.additional_data)
                if isinstance(obligation, TimedObligation)
                else {}
            ),
        }

    @callback
    def clear_obligations(call: ServiceCall) -> ServiceResponse:
        """Clear one member's obligations over an inclusive date range."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar = hass.data[DOMAIN][DATA_OBLIGATIONS].get(entity_id)
        if calendar is None:
            return {"cleared": 0}
        cleared = calendar.clear_obligations(
            call.data["start_date"], call.data["end_date"]
        )
        async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
        return {"cleared": cleared}

    @callback
    def add_obligation(call: ServiceCall) -> ServiceResponse:
        """Add an obligation to one family member's calendar."""
        entity_id = call.data[ATTR_ENTITY_ID]
        if hass.states.get(entity_id) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="person_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar = hass.data[DOMAIN][DATA_OBLIGATIONS].get(entity_id)
        if calendar is None or entity_id not in configured_obligation_members(hass):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="calendar_not_configured",
                translation_placeholders={"entity_id": entity_id},
            )
        calendar.add_obligation(
            call.data["start"],
            call.data["end"],
            call.data["obligation"],
            call.data["obligation_type"],
            call.data["additional_data"],
        )
        async_dispatcher_send(hass, SIGNAL_OBLIGATIONS_UPDATED)
        return {"added": True}

    hass.services.async_register(
        DOMAIN,
        "get_obligation",
        get_obligation,
        schema=GET_OBLIGATION_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "clear_obligations",
        clear_obligations,
        schema=CLEAR_OBLIGATIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "add_obligation",
        add_obligation,
        schema=OBLIGATION_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
