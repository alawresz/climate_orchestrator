# Architecture

Climate Orchestrator has one master `climate` entity that controls all radiator valves
(TRVs) and air conditioners. By default it also adds one `climate` entity per area
([ADR-0011](../decisions/0011-per-area-climate-entities.md)). One coordinator reads the
sensors, decides for each device, and sends the commands.

- **Domain:** `climate_orchestrator`
- **Minimum Home Assistant:** 2026.3

## Target hardware

The integration supports two classes of `climate` device. They differ in what can be
controlled:

| Class                    | Representative devices                                                | Control levers                                                                  |
| ------------------------ | --------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| **Radiator valve (TRV)** | Zigbee thermostatic valves such as the SONOFF TRVZB (via Zigbee2MQTT) | valve opening % (0–100), `local_temperature_calibration`, and a normal setpoint |
| **Air conditioner**      | mini-split / window / portable units (e.g. Midea-class)               | setpoint, mode, fan, swing; the sensor cannot be corrected                      |

Any Home Assistant `climate` entity in these classes works. The adapter reads the
capabilities of each device at runtime (heat, cool, dry, setpoint range and step) and
uses only those. See [Device control](device-control.md).

## High-level architecture

```mermaid
flowchart TD
    CE["climate.climate_orchestrator<br>(master) + room entities"]
    COMP["Companion entities<br>switch / number / select / sensor<br>(features and tuning)"]
    CO["SmartClimateCoordinator<br>(DataUpdateCoordinator)<br>shared runtime state · one control cycle per trigger"]
    CE -- "target, mode, preset" --> CO
    COMP -- "live settings" --> CO
    CO -- "sensor data" --> SN["sensing.build_snapshot<br>area→sensor map<br>staleness guard<br>home-wide average"]
    CO -- "control law" --> EN["control.engine.decide<br>comfort index<br>hysteresis + guards"]
    CO -- "device commands" --> AD["ClimateAdapter / devices<br>TRV: MPC valve or local offset<br>AC: setpoint bias"]
```

**Coordinator.** One `DataUpdateCoordinator` (`SmartClimateCoordinator`) owns the shared
runtime state and runs one control cycle per trigger. All entities read from it. The
decision logic is in modules that can be tested without Home Assistant: the `control/`
package, the `sensing/` snapshot and one `MpcController` per TRV. All device I/O goes
through `ClimateAdapter`.

The coordinator keeps the cycle, the subscriptions and the context. Three classes do the
other work, and entities reach them through the coordinator: `coordinator.areas` (room state
and bands), `coordinator.calibration` (all writes to TRV numbers) and
`coordinator.maintenance` (valve exercise). While `maintenance.running` is true, the cycle
must not restore TRV numbers, because that moves a valve during its exercise.

**Triggers.** A cycle runs when a tracked sensor or a managed device changes, when a
target, preset, mode or setting changes, and every 60 s (`UPDATE_INTERVAL_SECONDS`).

**Context.** A cycle that an event or a service call started keeps the Home Assistant
`Context` of that event. It passes the context to the device commands, number writes,
bus events and entity updates, so the logbook can show the cause. `WindowMonitor` and
`DrainMonitor` keep the context during their delay. The coordinator clears the context
at the end of the cycle and when a boost ends. Otherwise, a later 60 s cycle would show
the wrong cause. If a user or an automation waits for the current cycle to end, a sensor event
does not replace it as the cause of the next cycle.

### One control cycle

```mermaid
flowchart TD
    T["Trigger<br>sensor / device / setting change<br>or 60 s keepalive"] --> S
    S["build_snapshot<br>area→sensor resolution<br>staleness guard"] --> A
    A["Aggregation<br>home-wide average (or user override)<br>comfort index → effective temperatures"] --> B
    B["Desired band<br>preset or manual edges + per-area offset<br>+ adaptive cooling-comfort shift"] --> E
    E["control.engine.decide (pure)<br>per-device hysteresis latch<br>guards: frost > window > outdoor gating"] --> D{"per device"}
    D -- "TRV in mpc mode" --> X["MPC: observe + identify + optimise<br>scipy, in an executor job<br>(async_add_executor_job)"]
    D -- "TRV target/offset · AC" --> C["devices/command.py<br>decision → DeviceCommand<br>(AC bias + proportional anchor)"]
    X --> R
    C --> R["devices/reconcile.py<br>step-diff against last-known state<br>+ AC setpoint throttle"]
    R --> W["Writes via ClimateAdapter<br>per device, gathered with<br>return_exceptions=True"]
```

The SciPy code is synchronous, so the coordinator runs the MPC calculation in an executor
job (`hass.async_add_executor_job`). Each TRV has its own controller, so parallel jobs do
not share state.

## Repository layout

```
climate_orchestrator/
├── custom_components/
│   └── climate_orchestrator/
│       ├── __init__.py            # setup, coordinator wiring, platform forwarding, services
│       ├── manifest.json
│       ├── const.py               # domain, defaults, presets, tuning constants
│       ├── models.py              # SmartClimateData, DeviceReading, Band, Status (pure value objects)
│       ├── config_flow.py         # config + options flow (TRVs/ACs, outdoor sensor, weather entity, hints)
│       ├── brand/                 # in-integration icon.png/icon@2x.png (HA >= 2026.3 local brands)
│       ├── coordinator.py         # SmartClimateCoordinator: snapshot + control cycle + persistence
│       ├── runtime.py             # DeviceRuntime, AreaControlState, CycleContext
│       ├── areas.py               # AreaControl: room mute/boost, membership, master + room bands
│       ├── calibration.py         # TrvCalibrator: MPC valve + offset writes, number restore
│       ├── maintenance.py         # ValveMaintenance: valve exercise queue + schedule
│       ├── events.py              # EventBridge: edge-triggered bus events + bell notifications
│       ├── supervision.py         # DeviceSupervisor: command-ignored watchdog + manual-override takeover
│       ├── repairs.py             # repair-issue helpers (raise/clear Repairs notices)
│       ├── windows.py             # WindowMonitor: per-area window debounce + grace-delay rechecks
│       ├── persistence.py         # LearnedStateStores: schema-versioned stores + flash-wear limiter
│       ├── adaptation.py          # WeatherAdaptation: rmot, adaptive band, forecast cache
│       ├── settings.py            # NumberSetting/SwitchSetting registries + RuntimeSettings resolver
│       ├── entity.py              # shared base entity + hub DeviceInfo
│       ├── diagnostics.py         # downloadable diagnostics dump
│       ├── control/
│       │   ├── engine.py          # arbitration: guards + capability gating + per-area offset (pure)
│       │   ├── hysteresis.py      # OR-engage / AND-release demand law (pure)
│       │   ├── comfort.py         # apparent temperature + dew point (pure)
│       │   ├── adaptive_comfort.py# running-mean outdoor + saturating cool-edge relaxation (pure)
│       │   ├── adaptive_bias.py   # self-tuning AC setpoint bias (integral feedback) (pure)
│       │   ├── window.py          # window-open suppression + grace debounce (pure)
│       │   ├── slope.py           # least-squares home temperature slope (pure)
│       │   ├── throttle.py        # AC setpoint write throttling (pure)
│       │   ├── forecast.py        # hourly→per-step forecast expansion for preconditioning (pure)
│       │   ├── numeric.py         # shared clamp() helper (pure)
│       │   ├── runtime_stats.py   # runtime-fraction + cycles/hour integrals (pure)
│       │   └── mpc/
│       │       ├── model.py       # first-order thermal model + system ID (scipy)
│       │       ├── observer.py    # Kalman state estimate
│       │       ├── optimizer.py   # receding-horizon valve solve; scalar or forecast series (scipy)
│       │       └── controller.py  # stateful per-room MPC (observe + optimise + persist)
│       ├── sensing/
│       │   ├── registry.py        # area matching, snapshot build, staleness guard
│       │   └── aggregate.py       # mean-or-none / slope helpers (pure)
│       ├── devices/
│       │   ├── adapter.py         # ClimateAdapter: capabilities + read/apply over HA climate services
│       │   ├── model.py           # DeviceCommand / Mode / AdapterCapabilities (pure)
│       │   ├── command.py         # decision → device command (pure)
│       │   ├── reconcile.py       # step-diff command minimisation (pure)
│       │   ├── original_numbers.py # OriginalNumbers: save + write back the user's TRV numbers
│       │   ├── profiles.py        # DeviceProfile: per-model differences + matching (pure)
│       │   └── trv.py             # TRV number discovery + local-offset helpers
│       ├── climate.py             # whole-home master + offset-backed per-area ClimateEntities
│       ├── sensor.py / binary_sensor.py / switch.py / number.py / select.py
│       ├── icons.json / strings.json
│       └── translations/en.json
├── tests/                         # unit/ (mirrors the package) + ha/ (hass fixtures)
├── pyproject.toml                 # uv-managed, ruff + mypy + pytest config
├── .github/workflows/ci.yml       # ruff, mypy, pytest+coverage, hassfest, HACS (GitHub Actions)
├── .github/workflows/release.yml  # python-semantic-release on green CI
├── hacs.json
├── CHANGELOG.md
└── README.md
```
