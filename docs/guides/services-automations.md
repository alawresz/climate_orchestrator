# Services & automations

## Services

There are two services for radiator valves:

- **`climate_orchestrator.run_valve_maintenance`** opens the TRV valves fully and
  closes them again, so that they do not get stuck. The **Automatic valve maintenance**
  switch does this on a schedule.
- **`climate_orchestrator.reset_mpc_learning`** deletes the learned MPC model, so that
  the TRVs learn again.

Target the whole-home thermostat for all TRVs, or a room thermostat for the TRVs in that
room. To select specific TRVs, use the optional `trvs:` field.

```yaml
# Exercise all TRV valves once
action: climate_orchestrator.run_valve_maintenance
target:
  entity_id: climate.climate_orchestrator
```

```yaml
# Re-learn one room's thermal model from scratch
action: climate_orchestrator.reset_mpc_learning
target:
  entity_id: climate.climate_orchestrator
data:
  trvs:
    - climate.bedroom_trv
```

## Events

Important changes are sent on the event bus as `climate_orchestrator_event`, with a
`type` field. Each change sends one event, not one per cycle, so you can use them for
notifications directly:

| `type`                                                 | When                                                                                                       | Extra data                                                                                                                                |
| ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `frost_protection_started` / `_ended`                  | A room crosses the frost-protection temperature (either way).                                              | `entities`: the devices that heat.                                                                                                        |
| `dehumidifying_started` / `_ended`                     | The dew-point guard puts an AC in (or out of) dry mode.                                                    | `entities`                                                                                                                                |
| `window_pause_started` / `_ended`                      | An open window starts/stops suppressing one device (after the grace delay).                                | `entity_id`, `area_id`                                                                                                                    |
| `ac_drain_pause_started` / `_ended`                    | An AC is held off (or released) because its condensate tank needs emptying (after the grace window).       | `entities`: the paused ACs.                                                                                                               |
| `status_changed`                                       | The status sensor moves between `ok` / `degraded` / `initializing`.                                        | `from`, `to`, `unavailable_devices`                                                                                                       |
| `device_ignoring_commands` / `device_commands_applied` | The [command-ignored watchdog](../reference/troubleshooting.md#repairs) trips / the device complies again. | `entity_id`, `commanded_mode`                                                                                                             |
| `boost_started` / `boost_ended`                        | The boost preset engages / reverts (whole-home or on one room).                                            | optional `area_id` (room boost); started: `direction`, `previous_preset`, `until`; ended: `reason` (`expired`/`cancelled`), `reverted_to` |
| `manual_override_started` / `_ended`                   | A [manual takeover](how-it-controls.md#manual-override-takeover) of one device begins / ends.              | `entity_id`; started: `duration_minutes`; ended: `reason` (`expired`/`reasserted`/`unavailable`/`frost_protection`)                       |

Example:

```yaml
automation:
  - alias: "Frost protection engaged"
    triggers:
      - trigger: event
        event_type: climate_orchestrator_event
        event_data:
          type: frost_protection_started
    actions:
      - action: notify.mobile_app_your_phone
        data:
          title: "Frost protection!"
          message: "Forced heating: {{ trigger.event.data.entities | join(', ') }}"
```

## Bell notifications

Active frost protection, a degraded status and a full AC condensate tank also raise a
notification in the notification panel of Home Assistant (the bell in the sidebar). It
goes away when the condition ends. To turn these notifications off, use the **Event
notifications** switch. The bus events continue.

## Automation recipes

Get a notification when a device is offline or no temperature source is available:

```yaml
automation:
  - alias: "Climate Orchestrator needs attention"
    triggers:
      - trigger: state
        entity_id: sensor.climate_orchestrator_status
        to: "degraded"
        for: "00:05:00"
    actions:
      - action: notify.mobile_app_your_phone
        data:
          title: "Climate Orchestrator degraded"
          message: >-
            {{ state_attr('sensor.climate_orchestrator_status',
                          'unavailable_devices') | join(', ') or 'See log' }}
```

Change to the Away preset when everyone leaves, and back to Home on return:

```yaml
automation:
  - alias: "Climate follows presence"
    triggers:
      - trigger: state
        entity_id: zone.home
    actions:
      - action: climate.set_preset_mode
        target:
          entity_id: climate.climate_orchestrator
        data:
          preset_mode: >-
            {{ 'away' if states('zone.home') | int == 0 else 'home' }}
```

!!! tip

    You can also use the [binary sensors](../reference/entities.md#binary-sensors)
    (Window open, Frost protection active, Dehumidifying) and the diagnostic sensors in
    dashboards and automations.

Next: [Troubleshooting](../reference/troubleshooting.md)
