# How it controls

This page explains what the two setpoints mean, when a device starts and stops, and
what happens in each control cycle. For the design and the maths, see the
[control model](../internals/control-model.md).

## Two setpoints

A normal thermostat has one target. Climate Orchestrator uses a **band** with two
edges:

- **Heat setpoint:** the bottom of the band. Below it, heating starts.
- **Cool setpoint:** the top of the band. Above it, cooling starts.

Between the two edges nothing runs. This **neutral zone** stops the radiators and the
AC from working against each other, so you can leave heating and cooling enabled all
year. Each preset (Home, Away, Sleep) is one pair of setpoints, and you can edit both.

With only one kind of device, the thermostat has one setpoint. TRVs without an AC give
a **heat / off** thermostat. An AC without TRVs gives a **cool / off** thermostat. If
your AC is a heat pump, turn on **AC heating assist** to get the full heat/cool band.

## When a device starts and stops

For each device, Climate Orchestrator looks at two temperatures: the device's *own
room* and the *whole-home average*.

- **To start,** *one* of them must cross an edge. A cold bedroom starts its own
  radiator. If the home average is too warm, the AC can also start in a room that is
  still just inside the band.
- **To stop,** *both* must be back at target.

This difference stops a device from switching on and off for small changes in the
readings.

By default, the home average uses the area sensors of all rooms with managed devices.
You can select your own **whole-home average temperature / humidity sensors** in the
integration options instead, for example to include rooms without managed devices. If
such a sensor is unavailable or stale, the calculated average replaces it. The **Home
average source** diagnostic shows which one is in use (`external`, `computed`,
`fallback`, or `mixed` when temperature and humidity differ).

To control each room from its own sensor only, turn off the **Home average trigger**
switch (see the [reference](../reference/entities.md)).

## Where it aims

Heating continues to just above the heat setpoint: the setpoint plus the **Switching
tolerance** (0.3 °C by default). Cooling continues to just below the cool setpoint. A
room thus stays near the heat setpoint in winter and near the cool setpoint in summer,
which uses the least energy.

To make one room warmer or cooler than the others, use its **room thermostat** or its
**band offset** number. The room thermostat can also turn the room off or boost it. See
[Per-area band offsets](comfort-features.md#per-area-band-offsets) and
[Climate entities](../reference/entities.md#climate-entities).

## Feels-like temperature (Comfort index)

With **Comfort index targeting** on (default), control uses a "feels-like" temperature
that includes humidity. A humid room counts as warmer than its sensor reading, so
cooling starts a little earlier in humid weather and a little later in dry weather.
**Comfort humidity influence** sets how much humidity counts: `0` ignores it, `1` is
the full feels-like temperature, and more than `1` increases the effect. A separate
**dew-point guard** can run the AC in dry mode when the humidity is high.

You can leave this switch on without humidity sensors. A room without one uses its
plain temperature, and the other rooms use feels-like. If no humidity reading exists at
all, the *Home feels-like temperature* sensor shows `unknown` and the dew-point guard
does not run. When you add a humidity sensor to an area, that area starts to use
feels-like with no other change.

## Manual override takeover

If you turn the dial on a radiator or use the AC remote, Climate Orchestrator does not
change the device back. It leaves that device alone for the **Manual override
duration** (default 60 min, `0` disables this).

A change counts as manual if the device was at its commanded state and then moved away
from it without a command from the integration. The change must be in the mode, or in
the target by at least one step of the device. A change by another automation counts
too. A change in the first 30 seconds after a command does not count, because battery
TRVs can report old values late.

During an override:

- the device gets no commands;
- its MPC learning stops, because the model cannot explain these samples;
- the *HVAC action reason* sensor shows `Paused — manual override`, and the action
  sensor of the device shows the remaining minutes.

The override ends when the time is up, when the device goes offline, or when **frost
protection** needs the device. It also ends when you change the preset, mode or
setpoints on the whole-home thermostat (all devices) or on the room thermostat (that
room only). Each start and end is a [bus event](services-automations.md#events).

## Safety guards

Guards can override the decision. The first one that applies wins:

1. **Frost protection** heats a room that is below the frost temperature, also if a
   window is open or the room is turned off. It uses radiator valves only.
2. **Room off** stops all devices in a room that you turned off.
3. **AC drain protection** stops the AC when its condensate tank is full.
4. **Window open** stops the devices in a room with an open window or door, after an
   optional delay. With **AC ignores open windows** on, a portable AC ignores the
   window in *its own* room, but still stops for one in another room.
5. **Device capability:** a radiator cannot cool, and an AC heats only with **AC
   heating assist** on.
6. **Outdoor gating** blocks heating in mild weather and cooling in cool weather.

!!! warning

    Frost protection does not run while the whole-home thermostat is **Off**. To
    protect an empty home, use the **Away** preset instead of **Off**.

## Each cycle, step by step

A cycle runs when a relevant sensor changes, and at least once a minute. Devices under a
[manual override](#manual-override-takeover) are skipped, unless frost protection needs
them. For every other device, the cycle does these steps:

1. **Read** the temperature and humidity of the area and the home average. A sensor
   that has not reported for longer than the **Sensor staleness timeout** counts as
   missing, and the home average replaces it.
2. **Compare** the readings with the band. Below the heat setpoint the room needs heat,
   and above the cool setpoint it needs cooling.
3. **Decide** on heat, cool or idle. The decision includes what the device already does,
   because the rules to start and to stop are different.
4. **Apply the guards** in the order above.
5. **Send only the changes.** If the device already has the correct state, it gets no
   command.

## Examples

All examples use the **Home** preset (heat 20.5 °C, cool 24.5 °C) and default settings.

**A humid living room starts the AC.**
The living room reads 23.8 °C, which is below the cool setpoint. The room is humid, so
the [comfort index](#feels-like-temperature-comfort-index) treats it as about
24.8 °C, and the AC starts. The AC gets a setpoint below the cool target, so that its
own sensor does not stop it too early.

**One hot room also cools a comfortable room.**
The bedroom is at 24.1 °C and does not need cooling. A hot kitchen moves the *home
average* above the cool setpoint, so the AC in the bedroom starts too. Each room stops
when it is cool enough. With the **Home average trigger** switch off, the bedroom AC
would not start.

**A window opens while a room heats up.**
The study heats toward 20.8 °C when a window opens. With a **Window open delay** of 5
minutes, a short airing changes nothing. If the window stays open longer, the TRV in
that room stops until the window closes. The other rooms continue. If the room goes
below the frost temperature (7 °C by default), it heats again, also with the window
open.

**Humid but not hot: dry mode.**
The bedroom reads 24.0 °C at 90 % humidity. It does not need cooling, but the dew point
is above the 16 °C threshold. The dew-point guard runs the AC in **dry** mode until the
air is dry enough.

**A mild evening.**
It is 14 °C outside and **outdoor temperature gating** is on. Cooling is blocked,
because it is colder than 16 °C outside. Heating is allowed, but every room is inside
the band, so all devices are idle.

Next: [Comfort features](comfort-features.md)
