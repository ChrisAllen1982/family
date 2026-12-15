# Family for Home Assistant

## Installation

Install the integration with HACS or copy `custom_components/family` into your
Home Assistant configuration's `custom_components` directory, then restart.

## Family relationships

Add the Family integration from **Settings > Devices & services**. Choose an
existing person and select their children and pets, which must also be existing
`person` entities. Add another Family entry for each person you want to configure.
Use **Configure** on an entry to change or clear its relationships.

Each entry creates a sensor whose state is the number of selected children and
pets. Its `person`, `children`, and `pets` attributes contain entity IDs for use
in templates and automations. These links are directional and do not modify the
native Person configuration. If an entity ID changes, update the affected Family
configuration; recreate the entry if the configured person's own ID changes.

## Nearby family

Family automatically creates a `family` entity for each person specified in a
Family entry, including selected children and pets. For example, `family.chris`
mirrors the state and attributes of `person.chris`. Its
`nearby_family_members` attribute lists other specified person entity IDs within
the shared distance, including people without a direct relationship.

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
Clear the field to remove it. Only people with their own Family entry can have
a notification destination; linked children or pets need their own entry.

Use `notify.family` to send to every loaded entry with a notification entity,
or set `member` to a configured `person` entity to notify just that person.
Each person also has an action named after their person entity, for example
`notify.family_chris` for `person.chris`. Both actions accept `message` and an
optional `title`, forwarded via `notify.send_message`.

```yaml
- action: notify.family
  data:
    message: "Dinner is ready"
- action: notify.family
  data:
    member: person.chris
    title: "Family"
    message: "Dinner is ready"
- action: notify.family_chris
  data:
    message: "Dinner is ready"
```

Broadcasts skip people without destinations. If a destination is missing,
unavailable, or fails, delivery is attempted for the other recipients and the
action reports the failures. Selecting a person without a destination, or
broadcasting when none are configured, reports an error. Action names must not
conflict with existing notify actions.

If a Family entry reports that it has no configured person, remove that invalid
entry and add it again if needed. Other valid Family entries are unaffected.

## Validation

GitHub Actions runs HACS and Home Assistant Hassfest validation on pushes and
pull requests, daily, and when started manually from the Actions tab. HACS
validation may also report repository settings or missing brand assets that must
be addressed on GitHub.
