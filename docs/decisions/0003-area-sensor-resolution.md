# ADR-0003: Resolve room sensors from the Home Assistant area registry

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

For each device, the integration needs the temperature and humidity of the *room*. The sensor
in the device is not sufficient, because the sensor in a TRV is next to the hot radiator.

Most integrations ask the user to select a sensor for each valve. In a house with many TRVs,
this is a long form, and it becomes wrong when the user renames or replaces a sensor.

Home Assistant already has **areas**. Since HA 2025.2, an area has a `temperature_entity_id` and
a `humidity_entity_id` (**Settings → Areas → *Related sensors***).

## Decision

Do not ask the user for sensors. Each device uses the sensors **of its Home Assistant area**
(`sensing/registry.py`). The home average uses all these area sensors. A device without an area,
or in an area without a sensor, uses the home average. If there is no temperature source at all,
a repair notice appears.

This needs **Home Assistant 2025.2** or newer, the release that added
`area.temperature_entity_id`. The minimum is in `hacs.json` (`"homeassistant": "2025.2.0"`), and
a CI workflow tests it.

## Options Considered

### Option A: Explicit per-device sensor mapping in the config flow

**Pros:** no HA version floor; works on any HA.
**Cons:** a long setup; the same information is in Home Assistant already; it becomes wrong when
an entity is renamed or replaced.

### Option B: Area-registry resolution (chosen)

**Pros:** almost no configuration; it uses the areas that the user already has; it follows renamed
and replaced sensors automatically; the home average uses the same sensors.
**Cons:** requires HA 2025.2; the device needs an area, and the area needs a sensor.

## Consequences

- **Easier:** the user selects only the valves and the ACs.
- **Constraint:** versions before HA 2025.2 cannot work. The attribute is missing only at
  runtime, so a type check does not find the problem. The CI workflow thus runs the tests with
  HA 2025.2.
- **Related:** window/door detection resolves the same way (binary sensors in
  the device's area), entity- or device-level.
