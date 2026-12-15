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

## Validation

GitHub Actions runs HACS and Home Assistant Hassfest validation on pushes and
pull requests, daily, and when started manually from the Actions tab. HACS
validation may also report repository settings or missing brand assets that must
be addressed on GitHub.
