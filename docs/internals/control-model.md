# Control model

The control law consists of pure functions with their own tests: a band with two
setpoints, a hysteresis with different rules to start and to stop, a comfort index, and
guards.

## Two setpoints: the heating/cooling band

The master is a `heat_cool` climate entity with two setpoints
(`TARGET_TEMPERATURE_RANGE`): the **heating edge** `T_heat` and the **cooling edge**
`T_cool`.

- **Heat** when the measured value is `< T_heat`, and **cool** when it is `> T_cool`.
- **Neutral zone:** when `T_heat ≤ measured ≤ T_cool`, nothing runs. Heating and cooling
  thus cannot be necessary at the same time.
- `T` is the middle of the band, `(T_heat + T_cool) / 2`. It is a limit for the control
  targets below.

A preset sets both edges (see [Presets](#presets)). `set_temperature` sets them
directly.

## Hysteresis: start on one reading, stop on two

For each device, `x_local` is the value of its area and `x_home` is the home average.
Both are comfort-adjusted temperatures (see [Comfort index](#comfort-index-humidity-use)).
The control targets are limited to `T`, so they cannot cross:

```
T_cool_target = max(T_cool − tolerance, T)
T_heat_target = min(T_heat + tolerance, T)
```

**Cooling demand for a device:**

```
ENGAGE  when  x_local > T_cool  OR  x_home > T_cool
STAY ON until (x_local ≤ T_cool_target  AND  x_home ≤ T_cool_target)
        OR    x_local ≤ T_heat + release_offset         # opposite-edge early-out
```

**Heating demand (mirror):**

```
ENGAGE  when  x_local < T_heat  OR  x_home < T_heat
STAY ON until (x_local ≥ T_heat_target  AND  x_home ≥ T_heat_target)
        OR    x_local ≥ T_cool − release_offset
```

As a state machine per device:

```mermaid
flowchart LR
    OFF(["no demand"])
    HEAT(["HEAT<br>latched"])
    COOL(["COOL<br>latched"])
    OFF -- "local < T_heat<br>OR home < T_heat" --> HEAT
    HEAT -- "local AND home ≥ T_heat_target<br>or local ≥ T_cool − release_offset" --> OFF
    OFF -- "local > T_cool<br>OR home > T_cool" --> COOL
    COOL -- "local AND home ≤ T_cool_target<br>or local ≤ T_heat + release_offset" --> OFF
```

Notes on `control/hysteresis.py`:

- A device starts at the edge and continues to `edge ± tolerance`. This gap prevents
  short cycles, also in a narrow band. The device gets the same value as its setpoint
  (see [Device control](device-control.md)).
- `tolerance` is a `number` entity (default 0.3 K).
- `release_offset` is a `number` entity (default 0.5 K). It stops a device before it
  moves its room through the neutral zone to the opposite edge, for example when the
  home average keeps the AC on in a room that is already cool.
- With the `home_average_trigger` switch off, only `x_local` counts.
- The demand state of each device stays in the coordinator between cycles. All data of
  one device is in one `DeviceRuntime` object (`runtime.py`): demand, last command,
  AC throttle, MPC controller, last valve position, bias integral and runtime samples.

### Per-area band offset and room climate projection

Each area with a managed device has a **band offset** number (`area_offset_<area_id>`, in
°C, limited to ±`AREA_BAND_OFFSET_LIMIT`). A positive offset makes the room warmer. The
engine subtracts the offset from the *local* reading only and limits the result to
`[MIN_TEMP, MAX_TEMP]`. The home average does not change. The device setpoint and the MPC
target move by the same offset. Without that, a TRV closes at the unshifted target while
the engine still asks for heat. An area without a reading uses the home average, so the
offset does nothing there. Its room entity shows the band without the offset and rejects a
new target.

With **Expose per-room climate entities** on (default, see
[ADR-0011](../decisions/0011-per-area-climate-entities.md)), each area has a
`SmartClimateAreaClimateEntity`. It shows `master_display_band + offset`. When the user
changes the target, `control.numeric.compute_area_offset` calculates the new offset from
the displayed edges of the master. These edges already include the adaptive cooling
shift, so the shift does not become part of the offset. If one of two setpoints moves,
both edges move by that amount. A setpoint moved only if its *displayed* value changed,
because the other one comes back rounded: 20.5 °C shows as 69 °F, and that is 20.56 °C.

## Comfort index (humidity use)

If humidity is available, control uses a **feels-like** temperature:

- **Formula.** The Apparent Temperature (AT) of the Australian Bureau of Meteorology:
  `AT = T + 0.33·e − 0.70·ws − 4.00`. `e` is the water-vapour pressure from `T` and RH.
  `ws` is the wind speed, which is 0 indoors. The US Heat Index has different formulas
  for different ranges, but AT is one continuous function for heating and cooling. At
  low temperatures the effect of humidity is small.
- **Influence.** `effective = T + k·(AT − T)`, where `k` is the
  `comfort_humidity_influence` number (default 1.0). `0` ignores humidity. The result is
  the dry-bulb temperature if the `comfort_index_targeting` switch is off or humidity is
  missing.
- **Display.** The `home_feels_like_temperature` sensor and the `current_temperature` of
  the climate entity use the same value as control. The user can thus see why a device
  runs when the plain reading looks normal.

The functions are in `control/comfort.py`: `vapour_pressure`, `apparent_temperature`,
`dew_point` and `effective_temperature`.

### Adaptive cooling comfort (opt-in)

This feature moves the cool edge up when it is hot outside. It compares a running mean of
the outdoor temperature (RMOT, time constant about 1 day, persisted) with an **onset**,
`cool_edge + bias`:

```
excess     = max(0, RMOT − (cool_edge + bias))
cool_shift = max_shift · (1 − exp(−excess / response))
adaptive_cool = cool_edge + cool_shift
```

| Number                                | Default | Effect                                         |
| ------------------------------------- | ------- | ---------------------------------------------- |
| `adaptive_cooling_comfort_onset_bias` | +1 K    | where the shift starts                         |
| `adaptive_cooling_comfort_response`   | 5 K     | the excess at which 63% of the maximum applies |
| `adaptive_cooling_comfort_max_shift`  | 2 K     | the maximum, which the curve never reaches     |

The heat edge never moves. The formula replaced a model from EN 16798, which moved the
cool edge up in mild weather too.

The shifted edge is always calculated, and the `adaptive_cool_setpoint` sensor shows it.
Control uses it only if the `adaptive_cooling_comfort` switch is on. The code is in
`control/adaptive_comfort.py`.

### Dew-point guard

If the dew point of an area is above the threshold (`number`, default 16 °C) and its AC is
not cooling, the guard runs the AC in `dry` mode. A binary sensor shows this state. A
switch turns the guard on or off.

## Heat/cool coordination

In each cycle, `control/engine.py: decide` returns one decision per device. The first
rule that applies wins:

1. **Master off** (`master_off`): all devices are idle. No guard below runs, and this
   includes frost protection.
2. **Unavailable device** (`unavailable`): idle.
3. **Frost protection** (`frost_protection`): a heater runs if the plain temperature of
   its area is below the frost temperature.
4. **Room off** (`room_off`): idle if the climate entity of the area is off.
5. **AC drain protection** (`drain_full`, ACs only): idle, without cooling and dry mode,
   if the drain sensor has been on for longer than the grace period.
6. **Window open** (`window_open`): idle, see [below](#window-open-grace-delay). With
   `ac_ignore_window`, an AC ignores the window in its own area.
7. **Demand** from the hysteresis above, limited to what the device can do.
8. **[Outdoor gating](#outdoor-temp-gating)** can block the demand.
9. **Dew-point guard**: dry mode for an AC that is not cooling.

A device cannot heat and cool at the same time, and a unit test checks this. The
coordinator then builds the command (`devices/command.py`) and sends it with the
`ClimateAdapter` of the device.

**AC heating assist.** By default, only radiators heat. With the `ac_heating_assist`
switch on, an AC with a `heat` mode follows the same heating demand as a radiator.

## Outdoor-temp gating

The outdoor temperature comes from the outdoor sensor that the user selects. Without a
sensor, there is no gating. With the switch on:

- **heating** is blocked when outdoor ≥ `heat_off_outdoor`;
- **cooling** is blocked when outdoor ≤ `cool_off_outdoor`.

## Window-open grace delay

The guard finds the `window`, `door`, `opening` and `garage_door` binary sensors in the
area of the device. **Window open delay** (`number`, in minutes, default `0`) sets how
long a window can be open before the guard stops the devices.

The rule is a pure function
(`control/window.py: window_suppresses(raw_open, opened_at, now, delay)`). The state is in
`WindowMonitor` (`windows.py`): the time when each area opened, and one timer that starts
a cycle at the end of the shortest delay.

## Presets

A preset is a heating edge and a cooling edge:

| Edge   | Meaning                               | Entity                                                    |
| ------ | ------------------------------------- | --------------------------------------------------------- |
| `heat` | heat when the measured value is below | `number.climate_orchestrator_preset_<name>_heat_setpoint` |
| `cool` | cool when the measured value is above | `number.climate_orchestrator_preset_<name>_cool_setpoint` |

The presets are `Away`, `Home` and `Sleep`. A manual temperature change on the climate
entity changes to the `manual` preset, which keeps the edges that the user set. With only
one kind of device, one edge changes. All edges stay after a restart.

The **Presets** field in the config flow selects which presets exist. The numbers of the
other presets are removed at setup. `manual` is always the last entry. If the preset to
restore is not selected, the entity uses `home`, or `manual` if `home` is not selected.

### Boost

`boost` has no stored band. `_base_band_edges` takes the edges of the *previous* preset
and moves one of them by the **Boost offset** number. The direction is set once, at the
start. A setup with one kind of device has only one direction. A heat/cool setup uses the
side of the band middle where the home average is. The direction stays fixed, because
otherwise a heat boost would change to cooling when the room passes the middle.

A timer (`async_call_later`, **Boost duration**) goes back to the previous preset. The end
time is in the `boost_until` attribute. After a restart, the entity starts the timer for
the remaining time, or goes back immediately if the time is over. The engine, the guards,
MPC and the AC control see only the moved band. The adaptive cooling shift is off during a
cool boost.

The room entities use the same `control.numeric.push_band_edge` function and timer for one
area (`follow_master` / `boost`). A room boost does not change the stored `band_offset`.
Three rules apply. `coordinator.areas.area_band` gives the band of a room to its card and to the
engine, so that both use the same values:

- The room boost starts from the band without a boost of the master, which the master
  publishes as `unboosted_target_temp_low` and `unboosted_target_temp_high`. The two boosts
  thus do not add up, and a heat boost in a room replaces a cool boost of the home.
- The engine uses only the reading of the boosted room. One room cannot move the home
  average to its boosted target, so otherwise the boost would not stop there.
- A new target on a room while the master is in boost takes that room out of the boost
  (`left_home_boost`), until the next boost of the master starts. The offset is always the
  difference from the band without a boost. Otherwise the target would change when the boost
  ends.

### What the climate entity displays vs. controls

The entity shows the values that control uses:

- `current_temperature` is the feels-like temperature if `comfort_index_targeting` is on.
- `target_temperature_high` is the shifted cool edge if `adaptive_cooling_comfort` is on.

The plain values are always in the attributes `dry_bulb_temperature`,
`base_target_temp_low` and `base_target_temp_high`.

!!! warning "Reading the base band back"

    The coordinator reads the live **base** band directly from the master entity, not from
    the displayed `target_temp_high`. Otherwise it would shift the already shifted edge
    again in every cycle, or lag behind a preset number edit. `set_temperature` also stores
    the *base* band. If the user moves the cool setpoint while a shift is active, it changes
    to `new base + current shift`.
