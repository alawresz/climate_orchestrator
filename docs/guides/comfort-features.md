# Comfort features

These features change where the heating and cooling band is: presets, boost, a manual
band, room offsets, and two optional features that use the weather.

## Presets and their edges

Each preset (Home, Away, Sleep) is a heat setpoint and a cool setpoint. Heating runs
below the heat setpoint and cooling runs above the cool setpoint. You can set each one
from 7 to 35 °C.

| Preset         | Heat setpoint | Cool setpoint |
| -------------- | :-----------: | :-----------: |
| Away           |    16.0 °C    |    30.0 °C    |
| Home (default) |    20.5 °C    |    24.5 °C    |
| Sleep          |    19.5 °C    |    23.5 °C    |

Each setpoint is a `number` entity on the hub device (for example *Preset Home heat
setpoint*), so automations can change it too. A change to the active preset has effect
immediately.

To hide presets that you do not use, clear them in the **Presets** field of the
Configure dialog. This also removes their number entities. If you clear the active
preset, the thermostat changes to Home, or to the manual band if Home is not selected.

## Boost

**Boost** heats or cools harder for a limited time. It moves one edge of the current
band by **Boost offset** (default 2 °C) for **Boost duration** (default 30 min). Then
the previous preset comes back. Boost selects the direction when you start it:

- a heat-only setup gets more heat, and a cool-only setup gets more cooling;
- a heat/cool setup gets more heat if the home is in the lower half of the band, and
  more cooling if it is in the upper half.

All guards and room offsets stay active during a boost. The adaptive cooling shift
stops, because it would make the boost weaker.

A boost ends early when you select another preset, change the setpoints, or remove the
boost preset in the options. If you select Boost again, the time starts again. After a
restart of Home Assistant, the boost continues to its original end time.

If you set a target on a room thermostat while the master is in boost, only that room
leaves the boost and keeps your target. The next boost of the master applies to all rooms
again.

**Boost in one room:** if Boost is selected in the options, each room thermostat has
the presets **Follow master** and **Boost**. Boost on a room thermostat applies to that
room only. It uses the same offset and duration, and then goes back to **Follow
master**. The room stops at its own target and ignores the home average. If the master
is also in boost, the room boost replaces it in that room, so the two do not add up.

## The manual band

You can also move the setpoints directly on `climate.climate_orchestrator`. With TRVs
and an AC you get two setpoints. With only one kind of device you get one. See
[How it controls](how-it-controls.md).

## Per-area band offsets

Each managed area has an **`<area>` band offset** (default 0 °C, from −5 to +5 °C):

- a **positive** value makes the room **warmer**: it heats sooner and cools later;
- a **negative** value makes it cooler.

The offset applies to the reading of that area only and never to the home average. A
warmer bathroom thus does not change the other rooms. An area without a temperature
reading uses the home average, so its offset has no effect.

You can set the offset with its number entity, or with the room thermostat if **Expose
per-room climate entities** is on (default).

### Per-room thermostats

When you change the target temperature on a room thermostat, the integration stores the
difference from the master as the **band offset** of that room. It rounds the value to
0.5 °C and limits it to ±5 °C. In a room with heating and cooling, if you move one
setpoint, the other one moves by the same amount.

The room stores a difference and not a fixed temperature. If you change the master from
**Home** to **Sleep** or **Away**, all rooms follow, and a warmer room stays warmer.

Turn a room thermostat **Off** to stop heating, cooling and dehumidification in an
unused room, for example a guest bedroom. The reason sensor then shows
`Paused — room off`. **Frost protection** stays active in that room. Its sensors do not
count in the home average, so a hot unused room does not start the other ACs.

If you turn a room **On** while the master is off, the room stays idle and Home Assistant
shows a message. The room does not start the whole house. It starts when you turn on the
master.

## Relaxing the cooling when it's hot out (Adaptive cooling comfort)

With **Adaptive cooling comfort** on (off by default), the cool setpoint moves up when
it is hot outside. The heat setpoint never moves. The feature uses a slow running mean
of the outdoor temperature and needs an outdoor sensor:

```
onset      = cool setpoint + bias
excess     = max(0, running-mean-outdoor − onset)
cool shift = max shift × (1 − exp(−excess / response))
```

Nothing changes until the running mean is above the **onset**. Then the cool setpoint
moves up, at first quickly and then more slowly, and never by more than the **max
shift**. Three numbers set the curve:

- **max shift:** the limit of the shift;
- **onset bias:** how much warmer than the cool setpoint it must be outside before the
  shift starts;
- **response:** how slowly the shift grows.

With a Home preset of 20.5/24.5 °C and the defaults (onset 25.5 °C):

| Running-mean outdoor |   Cool setpoint    |
| -------------------: | :----------------: |
|              ≤ 22 °C | 24.5 °C (no shift) |
|                28 °C |      ~25.3 °C      |
|                33 °C |      ~26.1 °C      |
|                45 °C |      ~26.5 °C      |

!!! tip

    The **Adaptive cool setpoint** sensor shows the shifted value also when the switch
    is off. Watch it during a hot week before you turn the feature on.

## Pre-heating from the forecast (Forecast preconditioning)

With **Forecast preconditioning** on (off by default), a radiator can start to heat a
room before a cold spell arrives. It needs the **MPC calibration mode** and a weather
entity with an hourly forecast.

Normally MPC plans with the current outdoor temperature. With this feature it plans
with the hourly forecast for the next 0.5 to 8 h (**Preconditioning look-ahead**, default
2 h). If it gets colder, MPC opens the valve more in advance.

The forecast can only open the valve *more*. MPC calculates the opening with and without
the forecast and uses the larger value, so a warm forecast never makes a room cold now.
The integration gets a new forecast about every 15 minutes and ignores a forecast that
is older than 3 hours. If no weather entity is configured, a repair notice tells you.

For the calibration modes, see [Hardware](hardware.md). For the maths, see the
[MPC deep dive](../internals/mpc.md).
