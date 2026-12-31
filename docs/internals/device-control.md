# Device control strategies

The engine decides if a device must heat or cool. This page explains how that decision
becomes commands.

## The adapter

One class, `ClimateAdapter` (`devices/adapter.py`), controls every `climate` entity with
the standard Home Assistant services:

```python
class ClimateAdapter:
    def __init__(self, hass, entity_id, profile: DeviceProfile | None = None): ...
    def read(self) -> DeviceState: ...
    def capabilities(self) -> AdapterCapabilities: ...
    async def apply(
        self, command: DeviceCommand, *, context: Context | None = None
    ) -> None: ...
```

**Capabilities.** The adapter reads `can_heat`, `can_cool`, `can_dry`, `min_temp`,
`max_temp` and `target_step` from the attributes of the device. A standard TRV or AC thus
needs no code change.

**TRV numbers.** The `mpc` and `offset` modes need the `valve_opening_degree` or
`local_temperature_calibration` number of the TRV. `find_related_number`
(`devices/trv.py`) finds them by name. The user can change the name hints in the options
(`valve_opening_hints`, `calibration_hints`). `target` mode does not need these numbers.

**Device profiles.** If a model needs different handling, a `DeviceProfile`
(`devices/profiles.py`) describes the difference as data, for example another
temperature attribute or other number names. The profile is found in the device registry
by `(integration, manufacturer, model)`. See
[Adding hardware support](../project/adding-hardware.md) and
[ADR-0001](../decisions/0001-device-profiles.md).

## TRV controller (mpc, offset, target)

The `calibration_mode` select sets the mode:

- **`target` (default):** the TRV gets a mode and a setpoint.

- **`mpc`:** [MPC](mpc.md) calculates the **valve opening %**. When the room needs no
  heat, the valve gets **0%**. Otherwise the TRV would stay open and continue to heat.
  The TRVZB has two limits: `valve_opening_degree` applies when its own loop calls
  for heat, and `valve_closing_degree` applies when it does not. MPC writes
  `closing = 100 − opening`, so the position does not depend on that loop.

    !!! warning "Hardware-unvalidated"

        The effect of `valve_opening_degree` depends on the firmware of the TRVZB.
        MPC is not yet validated on real hardware.

- **`offset`:** a new `local_temperature_calibration` makes the TRV control to the
  temperature of the *room*. The temperature that the TRV reports already includes the
  active calibration, so the new value is
  `active + (area − reported)`. `area` is the feels-like temperature, the one that
  the engine stops on. The humidity thus moves the throttled calibration, and the
  setpoint stays fixed. A write needs a change of `OFFSET_MIN_CHANGE`,
  the interval `OFFSET_MIN_INTERVAL_SECONDS`, and a TRV reading that changed
  after the last write. Without the last condition, a slow report would add the
  same error two times.

- **[Forecast preconditioning](mpc.md#forecast-preconditioning)** (optional, `mpc` only)
  opens the valve more before a cold spell.

- If the number for `mpc` or `offset` is not found, the TRV uses `target` and a repair
  notice appears.

## AC controller: setpoint bias

The sensor in an AC cannot be corrected, so the integration changes the **setpoint**:

- **Bias.** The setpoint is below the cool target. Otherwise the sensor in the AC would
  stop it before the *room* is cool.
- **Self-tuning bias** (`self_tuning_ac_bias`, on by default,
  `control/adaptive_bias.py`). While the AC cools and the room is above target, an
  integral `Ki · error · dt` is added to the bias. When the AC does not cool, the
  integral goes down. The result stays between `ac_setpoint_bias` and
  `ac_setpoint_bias_max`. The integral is [persisted](persistence.md) per AC.
- **Compressor.** The compressor runs only while the setpoint is below the reading of the
  AC's own sensor. A fixed bias is thus not sufficient if that sensor reads cooler than
  the room. `build_command` uses the lower of two setpoints:
  `min(cool_target − bias, internal − drive)`, with
  `drive = max(room_eff − cool_target, AC_COOL_KICK)`. In a room that is 3 °C too warm,
  the setpoint is about 3 °C below the reading of the AC. The minimum, `AC_COOL_KICK`
  (1 °C), keeps the compressor on.
- **Stop.** The room sensor ends the cooling, because the engine removes the demand.
- **Limits.** `build_command` limits each setpoint to `min_temp` and `max_temp` of the
  device and rounds it to its step.
- **Mode.** `cool` for cooling demand, `dry` for the dew-point guard, otherwise off.
- **Fan and swing.** If the AC has `fan_modes` or `swing_modes`, the climate entity shows
  them and passes changes to the AC.
- **Heating assist** (`ac_heating_assist`, optional): see
  [Control model](control-model.md#heatcool-coordination).

### Write throttling

The calculated AC setpoint changes in most cycles. `_throttle_ac_setpoint`
(`control/throttle.py`) sends a new value only after a change of `AC_SETPOINT_MIN_CHANGE`
(0.5 °C) **and** `AC_SETPOINT_MIN_INTERVAL_SECONDS` (180 s). It repeats the value every
`AC_SETPOINT_KEEPALIVE_SECONDS` (900 s). A command that is not for cooling resets it, so
the next cooling run starts with a new value.

## Only changes are sent

`devices/reconcile.py` compares each command with the last known state of the device and
sends only the differences. This saves radio traffic and TRV battery:

- no setpoint write if the difference is smaller than one step of the device (for example
  0.5 °C, or 1 % valve opening);
- no mode, fan or swing write if the device already has that value;
- several triggers close together start one cycle.

## Manual-override takeover

The coordinator keeps the last command of each device. If the *old* state in a state
event matched that command and the *new* state does not (in the mode, or in the target by
at least one step), someone else changed the device. If the device never reached the
command, this is not an override but a case for the watchdog
[below](#availability-and-graceful-degradation). A manual change while a command is on
its way also goes to the watchdog.

While `DeviceRuntime.override_until` is set, `_control_one` still runs `decide()`, so that
the demand state is correct when the override ends. The decision gets the reason
`manual_override`, and nothing is written. MPC learning, the AC bias integral and the
watchdog stop too.

The override ends when the time is over, when the device becomes unavailable, when frost
protection needs the device, or when the user changes the master entity
(`clear_manual_overrides`) or the room entity (`clear_area_overrides`). The end time is not
persisted, so a restart also ends the override.

## Availability and graceful degradation

One device or sensor that fails must not stop the others:

- **Unavailable device.** The cycle skips a device that is `unavailable`, `unknown` or
  missing, and the `status` sensor lists it in `unavailable_devices`. The device comes
  back automatically and keeps its learned MPC state.
- **Unavailable sensor.** The home average uses only the available sensors. An area whose
  sensor is offline uses the home average (see [Sensing](sensing.md)).
- **Master entity.** It stays available while at least one managed device *or* one
  temperature source is available.
- **Errors.** Commands run per device with `return_exceptions=True`, so an error or a
  timeout is logged and the other devices continue.
- **Watchdog for ignored commands.** If the service calls succeed but the device does not
  change to the commanded mode for `COMMAND_IGNORED_SECONDS` (5 min), a repair notice
  appears. It goes away when the device has the correct mode. The limit is a time and not a
  number of cycles, because each sensor change also starts a cycle. Devices that are
  unavailable or return errors are not included.

### Post-restart warm-up

After a restart, devices and sensors need some time to report. The status is
`initializing` until there is a home temperature and every managed device has reported
once, but for not more than `STARTUP_GRACE_SECONDS` (120 s). If something is still missing
then, the status changes to `degraded`. A device that reported and then went away changes
the status to `degraded` immediately.

While the status is `initializing`, the `no_temperature_source` and `stale_sensor` repair
notices wait. Notices for wrong settings (for example an inverted band) appear
immediately. `build_snapshot` sets a first status without this rule, and the coordinator
corrects it.

Next: [Persistence](persistence.md)
