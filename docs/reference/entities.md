# Reference

The hub device has the master thermostat and the global settings. By default, each
managed Home Assistant area also has a device with a room thermostat, a band offset and
the diagnostics of its TRVs and ACs. You can change every setting at any time. Changes
have effect immediately and stay after a restart.

## Entities at a glance

| Entity                                                                | Purpose                                                                                       |
| --------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `climate.climate_orchestrator`                                        | The master thermostat: preset, mode, setpoints, and fan/swing if the AC supports it.          |
| `climate.<area>_thermostat`                                           | The room thermostat, one per managed area. It follows the master plus the offset of the area. |
| `sensor.*_home_average_temperature` / `_humidity`                     | The home averages.                                                                            |
| `sensor.*_home_feels_like_temperature`                                | The home average as a feels-like temperature.                                                 |
| `sensor.*_temperature_slope`                                          | How fast the home temperature changes (K/min).                                                |
| `sensor.*_adaptive_cool_setpoint`                                     | The cool setpoint after the adaptive cooling shift.                                           |
| `sensor.*_running_mean_outdoor_temperature`                           | Running mean of the outdoor temperature (diagnostic).                                         |
| `sensor.*_<trv>_mpc_*`                                                | MPC learning status per TRV, with the learned model as attributes (diagnostic).               |
| `sensor.*_<device>_*`                                                 | Action, runtime, cycles per hour and valve opening per device (diagnostic).                   |
| `sensor.*_hvac_action_reason`                                         | Why the home heats, cools or is idle, with the reason per device (diagnostic).                |
| `sensor.*_status`                                                     | `initializing`, `ok` or `degraded` (diagnostic).                                              |
| `binary_sensor.*_window_open` / `_frost_active` / `_dew_point_active` | Current state, for dashboards and automations.                                                |
| `select.*_calibration_mode`                                           | `target` (default) / `mpc` / `offset`.                                                        |
| `switch.*`                                                            | The feature switches (below).                                                                 |
| `number.*`                                                            | The tuning numbers, preset setpoints and area band offsets (below).                           |

## Climate entities

`climate.climate_orchestrator` is the master thermostat. With TRVs and an AC it has two
setpoints. With only one kind of device it has one. While **Comfort index targeting** is
on, its current temperature is the feels-like value, and the `dry_bulb_temperature`
attribute has the plain reading.

Each managed area also has a **room thermostat**. To keep only the master, turn off
**Expose per-room climate entities** in the options. A room thermostat shows the band of
the master plus the **band offset** of the area:

- A new target temperature changes the `<area> band offset`. In a room with two
  setpoints, both move by the same amount. The room still follows the preset of the
  master. If the area has no temperature reading, or if the band offset number is
  disabled, the room rejects a new target.
- **Off** stops heating, cooling and dry mode in that room (`Paused — room off`). **Frost
  protection** stays active. The sensors of that room do not count in the home average.
  A room that you turn on while the master is off stays idle until you turn on the master.
- The presets are `Follow master` and `Boost`, if Boost is selected in the options.
  Boost applies to that room only. If the master is also in boost, the room moves by
  the boost offset only once. A new target takes the room out of the boost of the master.
- A change on a room thermostat ends the
  [manual overrides](../guides/how-it-controls.md#manual-override-takeover) in that room
  only.

## Select: TRV calibration mode

| Control              | Default  | Description                                                                                                                                                                                                                                                                  |
| -------------------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| TRV calibration mode | `target` | How radiator valves are controlled. `target`: mode and setpoint only (safe). `offset`: corrects the sensor of the TRV. `mpc`: a learned model sets the valve opening. `mpc` and `offset` need the valve or calibration number of the TRV. Without it, the TRV uses `target`. |

## Numbers: comfort presets

Each preset has a heat setpoint and a cool setpoint, from 7 to 35 °C. Only the presets
that you select in the Configure dialog have these numbers. See
[Presets and their edges](../guides/comfort-features.md#presets-and-their-edges).

| Preset         | Heat setpoint | Cool setpoint |
| -------------- | :-----------: | :-----------: |
| Away           |    16.0 °C    |    30.0 °C    |
| Home (default) |    20.5 °C    |    24.5 °C    |
| Sleep          |    19.5 °C    |    23.5 °C    |

The [boost preset](../guides/comfort-features.md#boost) has two other numbers:

| Number         | Default | Range     | What it does                                   |
| -------------- | ------- | --------- | ---------------------------------------------- |
| Boost offset   | 2.0 °C  | 0.5–5 °C  | How far boost moves the heat or cool setpoint. |
| Boost duration | 30 min  | 5–240 min | How long the boost runs.                       |

## Switches: features

| Switch                      | Default | Description                                                                                                                                                                                                                             |
| --------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Home average trigger        | On      | When off, each room starts and stops from its **own** sensor only. A room without a sensor still uses the home average. The average sensors stay available.                                                                             |
| Comfort index targeting     | On      | Control with a feels-like temperature that includes humidity. **Comfort humidity influence** sets how much humidity counts. A room without a humidity sensor uses its plain temperature.                                                |
| Dew point guard             | On      | When the dew point of a room is above the **Dew point threshold** and the AC is not cooling, run the AC in **dry** mode.                                                                                                                |
| Window open detection       | On      | An open window or door sensor in the area of a device stops that device after the **Window open delay**. The sensors are found from the area. Frost protection overrides it.                                                            |
| AC ignores open windows     | Off     | For a portable AC with its exhaust hose in a window. The AC ignores an open window in its *own* room, but still stops for one in *another* room. TRVs always stop. Has effect only when Window open detection is on.                    |
| Outdoor temperature gating  | On      | Block heating at or above **Heating off above outdoor temperature**, and cooling at or below **Cooling off below outdoor temperature**. Needs an outdoor sensor.                                                                        |
| Frost protection            | On      | Heat any area with a TRV that is below **Frost protection temperature**, also with an open window or with the room turned off. Does not run while the master thermostat is **Off**.                                                     |
| AC heating assist           | Off     | Let an AC with a `heat` mode heat too. By default only radiators heat. In a setup with ACs only, the thermostat then gets a heat setpoint and a cool setpoint.                                                                          |
| Self-tuning AC bias         | On      | Tune the AC cooling setpoint bias automatically, between **AC cooling setpoint bias** and **Max AC cooling setpoint bias**.                                                                                                             |
| Adaptive cooling comfort    | Off     | Move the cool setpoint up when it is hot outside (see [Comfort features](../guides/comfort-features.md)). Needs an outdoor sensor.                                                                                                      |
| Forecast preconditioning    | Off     | Use the hourly forecast to heat a room before a cold spell (see [Comfort features](../guides/comfort-features.md)). Needs the MPC calibration mode and a weather entity.                                                                |
| Automatic valve maintenance | Off     | Open and close the TRV valves fully every **Valve maintenance interval** days. Not while a room is heating.                                                                                                                             |
| AC drain protection         | On      | For an AC with a condensate tank that you empty by hand. Stops cooling and dry mode when the **AC condensate drain / tank-full sensor** is on for longer than the **AC drain grace period**. Exists only with a drain sensor and an AC. |
| Event notifications         | On      | Show a notification in Home Assistant for frost protection, a degraded status and a full condensate tank. The [bus events](../guides/services-automations.md#events) do not depend on this switch.                                      |

## Numbers: tuning

| Number                                |             Default             |       Range        | Description                                                                                                                                                                                             |
| ------------------------------------- | :-----------------------------: | :----------------: | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Heat/cool release offset              |             0.5 °C              |        0–3         | Stops a device early when its room comes within this distance of the opposite edge, also if the home average is not yet at target. A larger value stops it sooner.                                      |
| `<area>` band offset                  |              0 °C               |        −5–5        | One number per managed area. A positive value makes the room **warmer**, a negative value makes it cooler. Does not change the home average.                                                            |
| Preconditioning look-ahead            |               2 h               |       0.5–8        | How far ahead **Forecast preconditioning** looks. A longer time starts the heating earlier.                                                                                                             |
| Switching tolerance                   |             0.3 °C              |        0–2         | How far past the setpoint a device continues. The targets are `heat setpoint + tolerance` and `cool setpoint − tolerance`, but never past the middle of the band.                                       |
| Comfort humidity influence            |               1.0               |        0–2         | How much humidity counts: `effective = dry-bulb + influence × (apparent − dry-bulb)`. `0` ignores humidity, `1` is the full feels-like temperature. Has effect only when Comfort index targeting is on. |
| Dew point threshold                   |              16 °C              |       10–22        | Above this dew point, the Dew point guard runs dry mode.                                                                                                                                                |
| Heating off above outdoor temperature |              20 °C              |        5–30        | At or above this outdoor temperature, heating is blocked.                                                                                                                                               |
| Cooling off below outdoor temperature |              16 °C              |        0–25        | At or below this outdoor temperature, cooling is blocked.                                                                                                                                               |
| Frost protection temperature          |              7 °C               |        3–12        | Below this temperature, frost protection heats the room.                                                                                                                                                |
| AC cooling setpoint bias              |             1.5 °C              |        0–5         | How far the AC setpoint is below the real target. The minimum when Self-tuning AC bias is on.                                                                                                           |
| Max AC cooling setpoint bias          |              4 °C               |       0.5–8        | The maximum for the self-tuning bias.                                                                                                                                                                   |
| Adaptive cooling comfort max shift    |              2 °C               |        0–5         | The largest shift of the cool setpoint.                                                                                                                                                                 |
| Adaptive cooling comfort onset bias   |              +1 °C              |        −3–3        | When the shift starts, relative to the cool setpoint. `+1` starts it when it is 1 °C warmer outside than the cool setpoint.                                                                             |
| Adaptive cooling comfort response     |              5 °C               |        1–10        | How slowly the shift grows: about 63% of the maximum is reached this many degrees above the onset.                                                                                                      |
| Window open delay                     |              0 min              |        0–30        | How long a window can be open before the devices in its area stop. `0` stops them immediately.                                                                                                          |
| AC drain grace period                 |             30 min              |       0–120        | How long the AC condensate drain / tank-full sensor must be on before the AC stops. `0` stops it immediately. Exists only with a drain sensor and an AC.                                                |
| Valve maintenance interval            |             30 days             |        1–60        | Days between two runs of Automatic valve maintenance.                                                                                                                                                   |
| Sensor staleness timeout              | 6 h (the UI shows minutes: 360) | 0–12 h (0–720 min) | An area sensor that has not reported for this long counts as missing, and a repair notice appears. `0` turns this off.                                                                                  |
| Manual override duration              |             60 min              |       0–480        | How long a device is left alone after a [manual change](../guides/how-it-controls.md#manual-override-takeover). With `0`, the next cycle changes the device back.                                       |

!!! note

    Each AC setpoint is limited to the range of the AC and rounded to its step, also
    with a large bias.

## Sensors

| Sensor                              | Description                                                                                                                         |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| Home average temperature / humidity | The home averages, from the sensors of the managed areas or from your own sensors if you configured them.                           |
| Home feels-like temperature         | The home average as a feels-like temperature, with **Comfort humidity influence** applied. Comfort index targeting uses this value. |
| Temperature slope (K/min)           | How fast the home average rises or falls.                                                                                           |
| Adaptive cool setpoint              | The cool setpoint after the adaptive cooling shift. Also available when the feature is off, so that you can see the effect first.   |

## Diagnostics

| Diagnostic                       | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| {TRV} MPC learning status        | `idle` (not in MPC mode), `learning` or `ready`. Attributes: `heating_gain` (K/min at full valve), `heat_loss` (1/min), `model_error` (RMS error of the model in K, lower is better), `relative_fit_error` and `samples`. `relative_fit_error` compares the error with the real temperature changes: `0` is a perfect model, and about `1` is no better than a guess of no change. It is `None` if there are too few samples or the temperature does not change. A value of `0.8` or more for 24 h raises a repair notice. |
| {device} action                  | The current action (idle, heating, cooling, drying, off or unavailable). Attributes: the last commanded mode and setpoint, and during a [manual override](../guides/how-it-controls.md#manual-override-takeover) also `manual_override` and `manual_override_remaining_min`.                                                                                                                                                                                                                                               |
| {device} runtime                 | Percentage of the last hour the device was running.                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| {device} cycles per hour         | How often the device started in the last hour. A high number means that it switches too often.                                                                                                                                                                                                                                                                                                                                                                                                                             |
| {TRV} valve position             | The last commanded valve opening % (in `mpc` mode).                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Running mean outdoor temperature | The slow running mean of the outdoor temperature. Adaptive cooling comfort uses it.                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Status (diagnostic)              | `initializing` after a restart, then `ok`. `degraded` if a managed device is unavailable or no temperature source is found. The `unavailable_devices` attribute lists the offline devices.                                                                                                                                                                                                                                                                                                                                 |
| Home average source              | Where the home averages come from: `computed` (the managed areas), `external` (your own sensors), `fallback` (your sensor is not usable, so the calculated average replaces it), or `mixed` (temperature and humidity differ). The attributes have the details.                                                                                                                                                                                                                                                            |
| HVAC action reason               | Why the home heats, cools, is idle or is paused, for example `Heating`, `Frost protection` or `Paused — window open`. The attributes have the reason for each device.                                                                                                                                                                                                                                                                                                                                                      |

The **Activity** panel of Home Assistant shows which user, automation or sensor caused a
change, also for commands to the TRVs and ACs and for pauses after a delay. A change
from the regular 60-second cycle or from the end of a boost has no cause there.

## Binary sensors

| Binary sensor           | Description                                                                        |
| ----------------------- | ---------------------------------------------------------------------------------- |
| Window open             | On when a window or door is open in a managed area. The attributes list the areas. |
| Frost protection active | On when frost protection heats a room.                                             |
| Dehumidifying           | On when the dew-point guard runs an AC in dry mode.                                |
