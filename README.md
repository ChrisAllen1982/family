# Family for Home Assistant

## Installation

Install the integration with HACS or copy `custom_components/family` into your
Home Assistant configuration's `custom_components` directory, then restart.

## Family relationships

Add the Family integration from **Settings > Devices & services**. Choose an
existing person and select their children and pets, which must also be existing
`person` entities. Family automatically creates an entry for each selected
person. Use **Configure** on their entry to change or clear their relationships
and other settings. Automatically created entries remain if the person is
removed from a relationship; remove the entry manually if it is no longer needed.

Each configured person's `family` entity has `person`, `children`, and `pets`
attributes containing entity IDs for use in templates and automations. Its state
mirrors the underlying person, not a relationship count. These links are
directional and do not modify the native Person configuration. If an entity ID
changes, update the affected Family configuration; recreate the entry if the
configured person's own ID changes.

Each person's entry also has `group.<person>_children` and
`group.<person>_pets`, containing their selected `person` entities. Both
groups remain available when empty and update when relationships change. If
an entity ID is already in use, Home Assistant assigns a different ID.

Optionally set a child's date of birth on their own Family entry. A configured
date also appears on their `family` entity.

Family maintains `group.parents`, `group.children`, `group.pets`,
`group.residents`, `group.adults`, and `group.resident_adults` containing the
original `person` entities. Parents have at least one configured child. Adults
are people who are not configured as children or pets, plus children with a
configured date of birth who are aged 16 or older. `group.resident_adults`
contains only adults whose resident switch is on. Membership updates at local
midnight as well as when configuration changes. The group IDs must not already
be in use.

Each non-pet member has a `switch.<name>_resident` switch controlling their
inclusion in residents. It defaults to on, or to the **Resident by default**
setting on the member's own entry. Changes to the default apply until the
switch is changed manually. The switch restores its last state across restarts
and settings reloads. Pets are excluded from residents and do not have a
resident switch, even if they also have another role.

Optionally select one or more existing `calendar` entities for each person's
Family entry. The associated entity IDs appear in the `calendars` attribute of
their `family` entity. Use **Configure** on their entry to change or clear the
selection. Family does not modify those calendars.
When at least one calendar is selected, `group.<person>_calendars` contains
the selected calendar entities and appears under that person's device. It is
removed when the selection is cleared.

Each resident has a `binary_sensor.<name>_scheduled_home` occupancy sensor. It is `on` when
there are no active events across their selected calendars and obligations
calendar, or when at least one active event has no location (including a blank
location). Otherwise it is `off`, and its `events` attribute lists the active
events with their source calendar. The sensor is removed while the person is
not a resident. With no selected calendars it is `on`. If a calendar cannot
be queried, the sensor is unavailable rather than assuming the person is home.
It updates on calendar changes and event boundaries, and refreshes at least
every five minutes.

`binary_sensor.family_scheduled_home` is an occupancy binary-sensor group of
the current residents' scheduled-home sensors. It is `on` if any member is on,
and `off` if at least one member is off and none are on. Like a Home Assistant
binary-sensor group, it is unavailable when all members are unavailable or
there are no members, and unknown when available members are all unknown.
When available, its `entity_id` attribute lists the current member sensors.

These replace the former `sensor` entities. Update dashboards and automations to
use the new entity IDs and `on`/`off` states; customizations to the old entities
are not carried over.

Use `family.get_member_events` to query a member's configured calendars. Provide
the person's entity ID, `start`, `include_obligations`, and exactly one of
`end` or `duration`. Times without a timezone use the Home Assistant local
timezone; duration uses Home Assistant's duration format. Events overlapping
the start-inclusive, end-exclusive interval are returned chronologically in
`events`, with `calendar` identifying each source. All-day event dates and
other event fields use the `calendar.get_events` response format. The member
must be in a loaded Family configuration. A member without configured calendars
has no events and is free for the entire requested period, even when obligations
are included. If a selected calendar is unavailable, the action reports an error
instead of returning an incomplete list.

```yaml
- action: family.get_member_events
  data:
    entity_id: person.chris
    start: "2026-12-23 09:00:00"
    duration:
      hours: 24
    include_obligations: true
  response_variable: member_events
```

`family.get_member_free_time` accepts the same member, time range, and
`include_obligations` fields. It returns `free_time`, a chronologically sorted
list of `start` and `end` ISO datetimes in Home Assistant's local timezone.
These are the gaps between overlapping events within the requested interval.
Set `hard_obligations_only: true` to ignore soft obligations while including
hard ones; it defaults to false and has no effect when obligations are excluded.
Untyped legacy obligations count as hard. As with the event query, an unavailable
calendar produces an error rather than potentially incorrect free time.

Both actions also accept a Family group containing people (for example
`group.residents` or `group.chris_children`) as
`entity_id`. A group response contains `members`, a mapping from each person
entity ID to that person's usual `events` or `free_time` result. An empty group
returns `{"members": {}}`; free time is calculated separately for each member.
Other Home Assistant groups are not supported. If any member's query fails, the
action reports the error rather than returning partial results.

```yaml
- action: family.get_member_free_time
  data:
    entity_id: person.chris
    start: "2026-12-23 09:00:00"
    end: "2026-12-23 17:00:00"
    include_obligations: true
    hard_obligations_only: true
  response_variable: free_time
```

The former `sensor.<name>_family` entities are removed. Update any automations
or templates using them to use the corresponding `family.<name>` attributes.

## Nearby family

Family automatically creates a `family` entity for each person specified in a
Family entry, including selected children and pets. For example, `family.chris`
mirrors the state and attributes of `person.chris`. Its
`nearby_family_members` attribute lists other specified person entity IDs within
the shared distance, including people without a direct relationship.
The family entity and, where applicable, obligation sensors, obligation calendar,
and resident switch are grouped under that member's device and Family entry.
Shared groups are listed under Family settings.

If that person's GPS location is missing, their state still mirrors the original
person and `nearby_family_members` is `null`. Other members without a usable
location are omitted from the nearby list and included in
`unavailable_family_members`. People not specified in Family entries are
excluded. Actions requiring a `person` entity must still use the original entity.

The shared distance defaults to 50 metres. Family creates a separate **Family
settings** entry automatically; use its **Configure** button to change the
distance. The boundary is inclusive.

## Relationship actions

The `family.get_parents` action returns direct parents in a `parents` list.
`family.get_owners` returns direct owners and all of their ancestors in an
`owners` list. Both lists contain unique, sorted person entity IDs and only
include relationships from loaded Family entries. A person with no matching
relationships produces an empty list.

For example, use the result in an automation or script:

```yaml
- action: family.get_owners
  data:
    entity_id: person.pet
  response_variable: pet_family
- action: notify.notify
  data:
    message: "Owners: {{ pet_family.owners | join(', ') }}"
```

For parents, call `family.get_parents` with the person's `entity_id` and read
the `parents` field of the response. Both actions require an existing `person`
entity; pets are represented by person entities in Family.

## Family notifications

Optionally select an existing **notify entity** on each person's Family entry.
Clear the field to remove it.

Use `family.notify` to send to every loaded entry with a notification entity,
or set `member` to a configured `person` entity to notify just that person.
Each person also has an action named after their person entity, for example
`family.notify_chris` for `person.chris`. Both actions accept `message` and an
optional `title`, forwarded via `notify.send_message`.

```yaml
- action: family.notify
  data:
    message: "Dinner is ready"
- action: family.notify
  data:
    member: person.chris
    title: "Family"
    message: "Dinner is ready"
- action: family.notify_chris
  data:
    message: "Dinner is ready"
- action: family.notify_owners
  data:
    entity_id: person.fudge
    title: "Pet update"
    message: "Fudge is home"
- action: family.notify_parents
  data:
    entity_id: person.harry
    message: "Harry is home"
```

`family.notify_parents` notifies direct parents; `family.notify_owners` notifies
owners and their ancestors. Both use the same relationship lookups as the
corresponding `get` actions, and accept a required `entity_id` and `message`
and an optional `title`. Related people without notification destinations are
skipped; if none have a destination, the action reports an error.

Broadcasts skip people without destinations. If a destination is missing,
unavailable, or fails, delivery is attempted for the other recipients and the
action reports the failures. Selecting a person without a destination, or
broadcasting when none are configured, reports an error. Action names must not
conflict with existing Family actions. If a person's ID would conflict with
`family.notify_parents` or `family.notify_owners`, use `family.notify` with
the `member` field instead.

The former `notify.family` and `notify.family_<name>` actions have moved to
`family.notify` and `family.notify_<name>`; update any automations using them.

If a Family entry reports that it has no configured person, remove that invalid
entry and add it again if needed. Other valid Family entries are unaffected.

## Obligations

Each family member with at least one configured calendar has a
`calendar.<name>_obligations` entity visible on the Calendars tab. Members need
their own Family entry with a calendar to add obligations. Clearing their last
configured calendar deletes their existing obligations and removes the
obligations calendar. Obligations appear as timed events with a start and end.
Use `family.add_obligation` to add an obligation and
`family.clear_obligations` to remove obligations from an inclusive date range:

```yaml
- action: family.add_obligation
  data:
    entity_id: person.chris
    start: "2026-12-18 09:00:00"
    end: "2026-12-18 10:00:00"
    obligation: Dentist
    obligation_type: hard
- action: family.clear_obligations
  data:
    entity_id: person.chris
    start_date: "2026-12-18"
    end_date: "2026-12-20"
```

Times without a timezone use the Home Assistant local timezone. The end must be
after the start. `obligation_type` can be `hard` or `soft` and defaults to
`hard` when omitted. Optional `additional_data` is a mapping of details to
preserve unchanged; for example, a travel obligation can use:

```yaml
- action: family.add_obligation
  data:
    entity_id: person.chris
    start: "2026-12-18 09:00:00"
    end: "2026-12-18 10:00:00"
    obligation: Travel to work
    additional_data:
      type: travel
      origin: Home
      stops:
        - School
      destination: Work
```

The obligations calendar's `uid` state attribute identifies its selected
current or next event. Use it with `family.get_obligation` to retrieve the
person, times, summary, hard/soft type and `additional_data`:

```yaml
- action: family.get_obligation
  data:
    uid: "{{ state_attr('calendar.chris_obligations', 'uid') }}"
  response_variable: obligation_details
```

For a calendar state-change trigger, use `trigger.to_state.attributes.uid` to
capture the selected event at that transition. The calendar state does not
necessarily change for every overlapping event. For a calendar event trigger,
use `trigger.calendar_event.uid` to look up that specific event, including when
events overlap. `calendar.get_events` does not include the UID.
An unknown or cleared UID
raises an error. UIDs and obligation data exist only while the obligation is
in memory. Legacy all-day entries with identical member, date and text have
ambiguous UIDs and cannot be looked up individually.

Each member with a configured calendar also has
`sensor.<name>_next_hard_obligation` and `sensor.<name>_next_obligation`
timestamp sensors. The first shows the start of the earliest ongoing or upcoming
hard obligation; the second includes both hard and soft obligations. Each is
`unknown` when none exists, and an ongoing event remains selected until it
ends. Both sensors are removed when the member has no configured calendars.
The former soft-only sensor is removed; update
any automations using it.
Clearing uses the obligation's local start date. Update existing
automations to replace the `date` field with `start` and `end`. Obligations are
stored in memory and do not survive a Home Assistant restart.

## Validation

GitHub Actions runs HACS and Home Assistant Hassfest validation on pushes and
pull requests, daily, and when started manually from the Actions tab. HACS
validation may also report repository settings or missing brand assets that must
be addressed on GitHub.
