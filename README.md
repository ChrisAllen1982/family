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

## Validation

GitHub Actions runs HACS and Home Assistant Hassfest validation on pushes and
pull requests, daily, and when started manually from the Actions tab. HACS
validation may also report repository settings or missing brand assets that must
be addressed on GitHub.
