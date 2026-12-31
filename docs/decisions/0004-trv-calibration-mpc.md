# ADR-0004: TRV calibration strategies, and model-predictive valve control

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

The sensor in a radiator valve is next to the hot radiator. It reads warmer than the room, so
the valve closes too early. There are three problems:

1. Users have many different TRVs.
2. Some valves have a `local_temperature_calibration` number, some have a
   `valve_opening_degree` number, and some have neither.
3. A room with a radiator reacts slowly, so simple on/off control goes over the target and then
   under it.

The solution must not need one specific capability, and it must not force a complex mode on
every user.

## Decision

Offer **three calibration modes** (the `TRV calibration mode` select):

- **`target` (default, safe).** The valve gets the heat target and controls itself. This works
  with every climate entity but does not correct the sensor.
- **`offset`.** Write `local_temperature_calibration = room − TRV's own reading`, so that the
  valve controls to the temperature of the *room*. This needs a calibration number.
- **`mpc`.** Control the `valve_opening_degree` with **model-predictive control**. A first-order
  model of each room (`dT/dt = gain·valve − loss·(room − outdoor)`) learns `gain` and `loss` with
  least squares (SciPy). A Kalman filter smooths the sensor, and an optimiser looks some minutes
  ahead. It can also use the weather forecast.

*Why MPC and not a PID?* The room reacts slowly, and the outdoor temperature has a large effect
that we can measure. The model includes both. A PID needs tuning for each room and does not use
the outdoor temperature. The user can also understand `gain` and `loss` in the diagnostics, but
not the gains of a PID.

## Options Considered

| Option                    | Pros                                                             | Cons                                                   |
| ------------------------- | ---------------------------------------------------------------- | ------------------------------------------------------ |
| Single `target` mode only | Simple; works everywhere                                         | Does not correct the sensor of the TRV                 |
| `target` + `offset` only  | Corrects the sensor                                              | Still on/off control; needs a calibration number       |
| Add `mpc` (chosen)        | Includes the delay and the outdoor temperature; can be inspected | SciPy dependency; more code to maintain                |
| PID instead of MPC        | Well known                                                       | Tuning for each room; does not use outdoor temperature |

## Consequences

- **Easier:** users start with a safe default and can change to a better mode. The learned
  parameters are visible and stay after a restart.
- **Harder:** the MPC calculations can fail numerically. The pure core
  ([ADR-0002](0002-pure-control-core.md)), the Hypothesis tests and limits in the code reduce
  this risk. SciPy runs in an executor, so it does not block the event loop.
- **Discovery:** the `number` entities are found by name hints, now in the device profiles
  ([ADR-0001](0001-device-profiles.md)).
- **Known limitation:** the model has one `gain` and thus assumes a constant radiator output.
  This is wrong for weather-compensated systems (district heating, outdoor-reset boilers), where
  the water is hotter in cold weather. The room still reaches its target, but the model fits less
  well. A [repair notice](../reference/troubleshooting.md#repairs) tells the user, and `offset`
  mode is then better. A model with the water temperature, `k·valve·(supply − room)`, can come
  later if users need it and have a sensor for it.
