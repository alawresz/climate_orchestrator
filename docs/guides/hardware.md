# Hardware

This page explains how a decision to heat or cool becomes commands for radiator valves
and air conditioners, and how to keep the valves from getting stuck.

## Driving the radiators (TRV calibration modes)

The sensor in a TRV is next to the hot radiator and reads warmer than the room, so the
TRV closes its valve before the room is warm. The **TRV calibration mode** select sets
how Climate Orchestrator corrects this:

- **`target` (default, safe).** The TRV gets the heat target as its setpoint
  (`heat setpoint + tolerance`) and controls the valve itself. This works with every
  TRV but does not correct the sensor. Start with this mode.

- **`offset`.** Climate Orchestrator writes the TRV's `local_temperature_calibration`
  with `active calibration + (room temperature − TRV's own reading)`, so the TRV's
  internal loop regulates to the **room** temperature instead of the air next to
  the radiator. With feels-like control on, the room temperature is the feels-like
  one. To save the TRV battery, it writes only when the correction moves
  by 0.5 °C or more, and at most once every 5 minutes.

- **`mpc` (Model Predictive Control).** Climate Orchestrator learns how each room heats
  up and sets the valve opening directly:

    1. **Model.** Each room has a simple model: `temperature change per minute = gain × valve − loss × (room − outdoor)`. `gain` is how fast a fully open
       valve heats the room, and `loss` is how fast the room loses heat.
    2. **Learning.** The integration calculates `gain` and `loss` from the measured
       temperatures. After about 6 samples the status changes from **learning** to
       **ready**. The values are attributes of the **MPC learning status** diagnostic
       and stay after a restart.
    3. **Filter.** A Kalman filter smooths the sensor readings.
    4. **Valve opening.** The integration simulates the next few minutes and writes the
       opening that brings the room closest to the heat target. When the room needs no
       more heat, it closes the valve **fully**.

The `mpc` and `offset` modes need the `valve_opening_degree` or
`local_temperature_calibration` number of the TRV. These are the names from
Zigbee2MQTT. For other brands, set the name hints in the options. If the number cannot
be found, the TRV uses `target` mode.

!!! warning

    The TRV valve and offset writes are not yet validated on real devices. Test them on
    your hardware before you rely on them.

Climate Orchestrator saves each TRV number before it writes to it the first time. It
writes the saved value back when you change to a mode that does not use that number,
after valve maintenance, when you remove the TRV from the options, and when you
remove the integration. If a number cannot be read, Climate Orchestrator does not
write to it.

!!! note "Upgrade from 0.35.1 or earlier"

    These releases did not save your values. If the TRV is in `mpc` or `offset` mode
    at the upgrade, Climate Orchestrator writes back valve limits of 100% and a
    calibration of 0 instead. If you had other values, set them again after you
    change the mode.

In `mpc` mode, a TRV with a `valve_closing_degree` number (SONOFF TRVZB) gets both
limits: opening `X` and closing `100 − X`. Do not set these two numbers by hand in
this mode.

For the maths, see the [MPC deep dive](../internals/mpc.md).

## Driving the air conditioner

An AC is controlled with its **setpoint** only. The sensor in an AC reads cooler than
the room, and the compressor runs only while the setpoint is below that reading. When
the room needs cooling, Climate Orchestrator thus calculates two setpoints and sends the
lower one:

1. **From the room:** `cool target − bias`. The **AC cooling setpoint bias** stops the
   AC from switching off before the room is cool. With **Self-tuning AC bias** on
   (default), the bias grows while the room is above target, up to **Max AC cooling
   setpoint bias**, and goes down again when the room is cool.
2. **From the sensor in the AC:** its reading minus the distance of the room from the
   target, and minus at least 1 °C. This keeps the compressor on, and it cools harder
   when the room is much too warm.

The result is limited to the range of the AC and rounded to its step. The room sensor
decides when cooling stops. If the dew point is high, the AC can run in **dry** mode
instead. If the AC has fan and swing modes, you can set them on the whole-home
thermostat.

The calculated setpoint changes a little in every cycle. To avoid many small commands,
the integration sends a new setpoint only after a change of 0.5 °C or more *and* at least
3 minutes. It also repeats the setpoint every 15 minutes.

## Valve maintenance

A TRV valve that stays in one position for a long time can get stuck. There are two ways
to move it:

- **By hand.** Call `climate_orchestrator.run_valve_maintenance`. It opens the valves
  fully and closes them again. See [Services & automations](services-automations.md).
- **Automatically.** Turn on the **Automatic valve maintenance** switch. The same
  movement then runs every **Valve maintenance interval** days (default 30), but not
  while a room is heating. If no valve number can be found, the integration logs a
  warning and tries again after the next interval.

Next: [Reference](../reference/entities.md)
