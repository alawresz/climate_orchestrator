# Introduction

Climate Orchestrator controls your TRVs and air conditioners as one system. All
devices work toward the same temperature range, and each one uses the sensor in its
own room. This page lists the features. To start now, go to
[Installation](installation.md).

## What it does

### Control

- **One master thermostat, plus one per room.** `climate.climate_orchestrator` holds
  the heating and cooling range and the presets. By default, each managed Home
  Assistant area also gets a thermostat entity. With it you can make the room warmer
  or cooler, turn it off (frost protection stays active), or boost it.
- **Room sensors.** Each device uses the temperature and humidity sensors of its Home
  Assistant area (**Settings → Areas → *Related sensors***). The home average is
  calculated from the same sensors.
- **Eager start, slow stop.** A device starts when its area *or* the home average
  crosses an edge of the range. It stops when *both* are back at target.
- **Heating and cooling do not overlap.** Nothing runs between the heat setpoint and
  the cool setpoint. Frost protection, open windows and outdoor temperature can
  override the decision.
- **Manual changes are respected.** If you adjust a TRV or an AC directly, the
  integration leaves that device alone for a set time. A change on the master
  thermostat ends all these overrides. A change on a room thermostat ends the
  overrides in that room only.

### Comfort

- **Feels-like temperature.** Control uses a temperature that includes humidity. A
  dew-point guard can run the AC in dry mode.
- **Presets and boost.** You select which presets the master offers: home, away,
  sleep and boost. **Boost** heats or cools harder for a set time, in the whole home
  or in one room.
- **Room offset.** Each area has an offset from −5 to +5 °C. You change it on the room
  thermostat or with the `<area> band offset` number. It applies to that area only and
  stays the same when you change the preset.
- **Adaptive cooling comfort (optional).** On hot days the cool setpoint moves up a
  little to save energy. The heat setpoint does not move. This needs an outdoor
  sensor.

### Devices

- **Air conditioners.** The AC gets a setpoint below the real target. Otherwise its own
  sensor would stop it before the room is cool. The integration tunes this difference
  by itself. If the AC has fan and swing modes, you can set them on the thermostat.
- **Radiator valves (optional modes).** The integration can correct the sensor of the
  TRV, or learn a model of the room and control the valve opening with MPC (Model
  Predictive Control). With a weather entity, MPC can heat a room before a cold spell.

### Monitoring

- **Diagnostics.** Each device shows its action, runtime, cycles, valve opening and
  learned model. A status sensor shows `initializing`, `ok` or `degraded`.
- **Notices.** Repair notices report configuration problems and devices that ignore
  commands. Bus events report each important change. Frost protection and a degraded
  status also raise a notification.
- **Failures stay local.** If one device or sensor goes offline, the others continue. A
  sensor that stops reporting is ignored.

## Requirements

- Home Assistant `2026.3` or newer.
- `scipy`. Home Assistant installs it at the first setup.
- A temperature sensor on the **area** of each managed device, under *Related
  sensors*. A humidity sensor is optional. Without a temperature sensor, the device
  uses the home average.

## Project status

All planned features are in place and have unit and integration tests. The TRV valve
and offset writes are **not yet validated on real devices**, so use the default
`target` [calibration mode](../guides/hardware.md) first.

!!! warning

    Keep an independent way to heat and cool your home until the integration has
    proven itself in your setup.

Next: [Installation](installation.md)
