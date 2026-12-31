# Troubleshooting

## The Status sensor

Look at the **Status** sensor on the hub device first:

- **`initializing`:** Home Assistant restarted, and not all sensors and devices are back
  yet. Some repair notices wait until this is over.
- **`ok`:** there is a temperature reading, and all managed devices are available.
- **`degraded`:** a managed device is unavailable, or no temperature source is found. The
  `unavailable_devices` attribute lists the devices.

!!! tip

    [Services & automations](../guides/services-automations.md#automation-recipes) has an
    automation that tells you when the status changes to `degraded`.

## Activity log

To find out why a TRV or AC started, stopped or paused, open the **Activity** card on
the Climate Orchestrator device page, or on the TRV or AC. Click an entry, for example
*{device} action*. **What happened** shows the user, automation or sensor that caused
it.

A change from the regular 60-second cycle or from the end of a boost has no cause there.
For these, look at *HVAC action reason* or turn on [debug logging](#enable-debug-logging).

## Repairs

A repair notice appears for the problems below. It goes away when the problem is solved.

**A feature is on, but something that it needs is missing:**

- **Adaptive cooling comfort** without an outdoor sensor.
- **Forecast preconditioning** without a weather entity, or with one that has given no
  hourly forecast for hours.
- **AC heating assist** without an AC that has a `heat` mode.
- **Dew point guard** with ACs, but none with a `dry` mode.
- **AC ignores open windows** without an AC.
- **AC drain protection** with a drain sensor that is missing or unavailable. The AC then
  runs without this protection.

An AC that is offline does not cause the `heat` and `dry` notices, because its modes are
not known.

**A sensor or a setting has a problem:**

- An area sensor has not reported for longer than the **Sensor staleness timeout**.
- No temperature source is available for any device.
- The cool setpoint is below the heat setpoint.

After a restart, the first two wait until the **Status** sensor is no longer
`initializing`.

**A TRV cannot use its calibration mode:**

- The `valve_opening_degree` or `local_temperature_calibration` number of a TRV in `mpc`
  or `offset` mode is not found. The TRV uses `target` mode until it is.
- The MPC model of a TRV has fit its room badly for more than a day. The usual cause is a
  [weather-compensated system](limitations.md). Use `offset` mode for this TRV.

**Commands do not work:**

- The control cycle failed several times in a row. The devices get no new commands.
- A device accepts commands but has not changed to the commanded mode for 5 minutes. Look
  for a child lock, a weak radio signal, an empty battery, or a problem in the integration
  of the device.

## Download diagnostics

On the device page, open ⋮ and select *Download diagnostics*. The JSON file has the
configuration, the settings, the last sensor readings, the decision and reason for each
device, and the learned state.

## Enable debug logging

The debug log shows the readings, decisions and commands of each cycle. To turn it on, go
to **Settings → Devices & Services → Climate Orchestrator → ⋮ → Enable debug logging**.
When you turn it off again, Home Assistant downloads the log. To keep it on after a
restart, add this to `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.climate_orchestrator: debug
```

When you report an issue, attach the diagnostics JSON and a debug log of a few minutes.

## FAQ

**My TRV's valve number isn't found (a repair says the calibration number is
missing).**
The MPC and offset modes look for the names that Zigbee2MQTT uses
(`valve_opening_degree` and `local_temperature_calibration`). If your TRV uses other
names, add them to the **name hints** fields in the Configure dialog. See
[First setup](../getting-started/first-setup.md#advanced-trv-discovery-hints).

**A room is being controlled against the home average instead of its own
sensor.**
The area of the device has no temperature sensor, or the sensor is stale. Assign one
under **Settings → Areas → *Related sensors***, or check the battery and the connection
of the sensor. If your sensors report rarely, increase the **Sensor staleness timeout**.

**Adaptive cooling comfort / outdoor gating does nothing.**
Both need an outdoor temperature sensor in the integration options.

**Forecast preconditioning does nothing.**
It needs the **MPC calibration mode** *and* a weather entity with an hourly forecast.

**The thermostat shows a different temperature than my sensor.**
While **Comfort index targeting** is on, the thermostat shows the feels-like
temperature. The plain reading is in the `dry_bulb_temperature` attribute.

**MPC mode isn't doing anything yet.**
After the installation or a learning reset, MPC needs a few hours of heating to learn the
room. The *MPC learning status* sensor changes from `learning` to `ready`.

Next: [Known limitations](limitations.md)
