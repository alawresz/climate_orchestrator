# Adding hardware support

Climate Orchestrator supports every standard Home Assistant `climate` entity. If a device
uses other attributes or other names for its numbers, add a **device profile**. The adapter
and the coordinator do not change. For the reasons behind this design, see
[ADR-0001](../decisions/0001-device-profiles.md).

## The model

A [`DeviceProfile`][src] is a frozen dataclass. The defaults describe a standard `climate`
entity, so a profile sets only the fields that are different:

| Field               | Purpose                                           | Default                 |
| ------------------- | ------------------------------------------------- | ----------------------- |
| `name`              | Identifier for logs/tests                         | `"generic"`             |
| `current_temp_attr` | Attribute carrying the room temperature           | `current_temperature`   |
| `target_temp_attr`  | Attribute carrying the active setpoint            | `temperature`           |
| `valve_hints`       | Name fragments for the valve-opening `number`     | `None` (use configured) |
| `calibration_hints` | Name fragments for the local-calibration `number` | `None` (use configured) |
| `cuts_off_decimals` | Room sensor that at times drops the decimals      | `False`                 |

The profile of an entity is found by `(integration, manufacturer, model)` from the device
registry. The first matcher that returns `True` wins. If none does, the device gets
`GENERIC`. You can test a profile without Home Assistant.

## Adding a profile

Edit `custom_components/climate_orchestrator/devices/profiles.py`:

1. **Describe the device.** Add a `DeviceProfile` with the fields that are different:

    ```python
    ACME_TRV = DeviceProfile(
        name="acme_trv",
        # This valve reports the room under a vendor attribute...
        current_temp_attr="local_temperature",
        # ...and names its valve number differently.
        valve_hints=("acme_valve_level",),
    )
    ```

2. **Match it.** Add a function that checks the lower-case identity, and add it to
   `_PROFILES`:

    ```python
    def _is_acme_trv(integration, manufacturer, model):
        return manufacturer == "acme" and model is not None and "trv" in model


    _PROFILES = (
        (_is_sonoff_trvzb, SONOFF_TRVZB),
        (_is_acme_trv, ACME_TRV),
    )
    ```

    Zigbee2MQTT and ZHA often report the same model but a different manufacturer. The
    SONOFF TRVZB matcher thus checks only the model.

3. **Test it.** Add a test to `tests/unit/devices/test_profiles.py`. If you have the
   registry data of a real device, also add one to `tests/ha/test_device_profiles.py`.

## What a profile cannot do yet

A profile changes how the integration **reads** a device and **finds** its numbers. It
cannot change how the integration **writes**, for example the order of mode and setpoint, or
a delay between them. This is phase 4 in [ADR-0001](../decisions/0001-device-profiles.md) and
will be added when a real device needs it. If you have such a device, open an issue.

[src]: https://github.com/alawresz/climate_orchestrator/blob/main/custom_components/climate_orchestrator/devices/profiles.py
