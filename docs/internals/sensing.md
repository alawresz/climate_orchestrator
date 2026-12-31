# Sensing and aggregation

Each control cycle starts with a snapshot of the sensors
(`sensing/registry.py: build_snapshot`). This page explains which sensors a device uses, how
the home average is calculated, and what happens to stale sensors.

## Area sensor resolution

In Home Assistant, each **area** can have one temperature and one humidity sensor
(**Settings → Areas → *Related sensors***). The area registry stores them as
`temperature_entity_id` and `humidity_entity_id`. The integration uses only these and does
not search for other sensors in the area:

1. `resolve_area_id` finds the **area** of each managed entity, or else the area of its
   device.
2. The snapshot reads the sensors of that area.
3. If the area has **no sensor**, the device uses the **home average** and not its own
   internal reading.

Each cycle reads the area registry again, so a change of the area sensor has effect without
a reload.

## Units

All control code runs in Celsius. Values are converted where they enter or leave
(`util.py: to_celsius` / `from_celsius`), so a Fahrenheit system works the same way:

| Value                                    | Unit                                       |
| ---------------------------------------- | ------------------------------------------ |
| Room, home and outdoor sensors           | the sensor's `unit_of_measurement`         |
| Climate attributes and `set_temperature` | the unit of the Home Assistant system      |
| Forecast                                 | the weather entity's `temperature_unit`    |
| TRV calibration number                   | its `unit_of_measurement`, as a difference |
| Integration settings, `base_*` values    | Celsius, also on a Fahrenheit system       |

On a Fahrenheit system, Home Assistant shows setpoints as whole degrees. A readback
within 0.3 K of the command therefore counts as reached. Without this, the same
setpoint would be written again on every cycle.

## Home-wide average

The **home average** is the mean of all area sensors in use, one for temperature and one for
humidity. Each cycle calculates it again. It is available as
`sensor.climate_orchestrator_home_average_temperature` and `_home_average_humidity`. The
helper functions are in `sensing/aggregate.py`.

An area whose room thermostat is off does not count, because a hot unused room would start
the AC in the others. If no other area has a reading, it counts again, because a device
without an area sensor needs a home average.

### User override

The user can select other sensors for the home average (`home_temperature_sensor` and
`home_humidity_sensor`). They replace the calculated mean everywhere. If such a sensor is
unavailable, stale or has no valid number, the calculated mean is used.

!!! note "NaN and inf"

    Python accepts `nan` and `inf` as floats without an error. All numeric values are thus
    read with `util.as_float`, which rejects them.

### Provenance diagnostic

The snapshot stores the source of each average (`home_temp_source` and
`home_humidity_source`: `computed`, `external` or `fallback`). The `home_avg_source`
diagnostic sensor shows it, or `mixed` if the two are different.

## Sensor staleness guard

A Zigbee sensor can stop reporting and still be "available". An area sensor that has not
reported for longer than the `sensor_max_age` number (default 360 min, `0` turns this off)
thus counts as **missing**. Its value is not used, its ID goes into
`SmartClimateData.stale_sensors`, and the `stale_sensor` repair notice appears.

The age comes from `last_reported` and not from `last_changed`. Otherwise a room with a
constant temperature would look stale.

## Readings with the decimals cut off

The Aqara FP300 repeats its reading each hour without the decimals (20.97 as
20), sometimes just before the full value. Taken literally, that starts heating
in a warm room. For this model only (the `cuts_off_decimals` field of its
[device profile](../project/adding-hardware.md)), `build_snapshot` reads a whole
number as a range (20 is 20.00 to 20.99) and uses the value in it that is
nearest to the last decimal reading. A step of more than one whole number from that reading is accepted as
it is. The last decimal readings are [persisted](persistence.md), because the
cut-off value is often the first one after a restart.

Readings from all other sensors are used as they are. A sensor with steps of 0.5
really is at 20.0 after 20.5. The model comes from the device registry, so a
template or group helper on top of an FP300 does not get the correction.

For offline devices and the status sensor, see
[Device control](device-control.md#availability-and-graceful-degradation).
