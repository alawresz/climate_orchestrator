# First setup

You configure Climate Orchestrator in one form in the UI. This page explains every
field. To change a field later, open **Configure** on the integration, which shows the
same form. You can add the integration only once per Home Assistant instance.

## Before you start: areas and sensors

You do not select a sensor for each device. The integration uses the sensors of the
device's Home Assistant **area**:

1. Assign each TRV and AC to the area (room) that it heats or cools.
2. On each of those areas, assign a temperature sensor under **Settings → Areas →
   *Related sensors***. Add a humidity sensor if you have one.

If an area has no temperature sensor, its devices use the whole-home average.

!!! tip

    With a humidity sensor, control uses a "feels-like" temperature instead of the
    plain reading. See [How it controls](../guides/how-it-controls.md).

## The setup form

Open **Settings → Devices & Services → Add Integration → "Climate
Orchestrator"**.

### Devices (pick at least one)

| Field                      | What it is                                             |
| -------------------------- | ------------------------------------------------------ |
| **Radiator valves (TRVs)** | The radiator-valve `climate` entities to orchestrate.  |
| **Air conditioners**       | The air-conditioner `climate` entities to orchestrate. |

Select at least one TRV or AC. With TRVs only, you get a heat-only thermostat. With
ACs only, you get a cool-only thermostat. With both, you get a heat setpoint and a cool
setpoint.

### Optional sources

| Field                                                                                | What it is                                                                                                                                                                                                         |
| ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Outdoor temperature sensor (optional)**                                            | A `sensor` with the temperature device class. Used for outdoor gating and adaptive cooling comfort.                                                                                                                |
| **Weather entity (optional, for forecast preconditioning)**                          | A `weather` entity that provides the hourly forecast for preconditioning.                                                                                                                                          |
| **Whole-home average temperature sensor (optional, overrides the computed average)** | Replaces the computed whole-home average temperature; falls back to computed if unavailable.                                                                                                                       |
| **Whole-home average humidity sensor (optional, overrides the computed average)**    | Replaces the computed whole-home average humidity; falls back to computed if unavailable.                                                                                                                          |
| **AC condensate drain / tank-full sensor (optional)**                                | A `binary_sensor` that turns on when an AC's condensate tank needs emptying (for units without a drain line). If it stays on longer than the **AC drain grace period**, the AC stops. See **AC drain protection**. |

For the effect of the home average on control, see
[How it controls](../guides/how-it-controls.md).

### Presets and per-room thermostats

| Field                                | Default                  | What it is                                                                                                                                 |
| ------------------------------------ | ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ |
| **Presets**                          | Home, Away, Sleep, Boost | Which presets the master thermostat offers. Only selected presets get their tuning `number` entities; the manual band is always available. |
| **Expose per-room climate entities** | On (`true`)              | Creates a thermostat entity and a device for each managed Home Assistant area. Turn it off to keep only the hub device.                    |

### Advanced: TRV discovery hints

| Field                                                         | Default                                                                      | What it is                                                                                  |
| ------------------------------------------------------------- | ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| **TRV valve-opening number name hints (comma-separated)**     | `valve_opening_degree, valve_opening, valve_position`                        | Name fragments used to discover each TRV's valve-opening `number` entity (MPC mode).        |
| **TRV local-calibration number name hints (comma-separated)** | `local_temperature_calibration, temperature_calibration, temperature_offset` | Name fragments used to discover each TRV's local-calibration `number` entity (offset mode). |

Only the `mpc` and `offset` [calibration modes](../guides/hardware.md) use these
fields. The defaults match the names from Zigbee2MQTT. If your TRV uses other names, add
them here.

!!! note

    All other settings are switches, numbers and selects on the hub device. You can
    change them at any time without a reload.

## What appears after setup

- **The hub device, `Climate Orchestrator`.** It has the master thermostat
  `climate.climate_orchestrator`, the whole-home sensors, the feature switches, the
  tuning numbers and the **TRV calibration mode** select.
- **One device per managed area**, if **Expose per-room climate entities** is on. It has
  the room thermostat, the `<area> band offset` number, and the diagnostic sensors of
  the TRVs and ACs in that room. If a TRV or AC has no area, its diagnostics stay on the
  hub device.

For the full list, see the [reference](../reference/entities.md).

## Where to go next

- [How it controls](../guides/how-it-controls.md): when devices start and stop.
- [Comfort features](../guides/comfort-features.md): presets, boost, room offsets and
  weather features.
- [Reference](../reference/entities.md): every entity and setting, with defaults.

Next: [How it controls](../guides/how-it-controls.md)
