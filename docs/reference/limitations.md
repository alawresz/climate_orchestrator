# Known limitations

- **One home per Home Assistant instance.** You can add the integration only once.
  Rooms do not have their own schedules or their own Home, Sleep and Away presets. For
  changes by time of day, use automations that set the master preset, a room offset, or
  a room thermostat to off.
- **Frost protection needs the master on.** It does not run while the whole-home
  thermostat is **Off**, and it uses radiator valves only.
- **A room needs its own sensor.** If the area of a device has no temperature sensor,
  the device uses the home average only, and its room thermostat rejects a new target.
- **TRV numbers are found by name.** The MPC and offset modes look for the `number`
  entities of the TRV by name. The defaults match Zigbee2MQTT and SONOFF. For other
  brands, set the name hints in the options.
- **MPC must learn first.** After the installation or a learning reset, MPC usually needs
  a few hours of heating before its model fits the room. See the *MPC learning status*
  sensors.
- **MPC assumes that the water temperature is constant.** In a **weather-compensated**
  system (most district heating, and condensing boilers with an outdoor-reset curve),
  the water is hotter in cold weather, so the same valve opening gives more heat. The
  model cannot show this. The room still reaches its target, but the model fits less
  well, pre-heating is less accurate, and the temperature can go over or under the
  target for a short time when the water temperature changes quickly. **`offset` mode is
  often better in such a system.** A repair notice tells you if the model of a TRV fits
  badly for a long time.
- **Forecast preconditioning can only add heat.** It needs an hourly forecast and does
  not pre-cool.
- **The detection of manual changes is not perfect.** A manual change at the same moment
  as a command can be missed. A status report at the same moment as a new command can
  start an override by mistake. Both are rare. In the worst case, one device is left
  alone for the **Manual override duration**. To end the override, change the preset, mode
  or setpoint on the thermostat.
- **Devices must be standard Home Assistant `climate` entities** with `hvac_modes`,
  `current_temperature` and a minimum and maximum temperature.

For the design behind these limits, see the [internals](../internals/architecture.md).
