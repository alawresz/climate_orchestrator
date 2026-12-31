# Model Predictive Control

In `mpc` calibration mode, each TRV has its own Model Predictive Controller. It learns how
the room heats up and calculates the **valve opening %**. All parts are pure functions with
unit tests on simulated rooms, so the tests need no hardware.

The solver is `scipy` (in `requirements` in `manifest.json`). `do-mpc` and `cvxpy` were
rejected because they are too large. SciPy is synchronous, so the coordinator runs it in an
executor job (`hass.async_add_executor_job`). Parallel jobs do not share state.

One cycle:

```mermaid
flowchart LR
    M["measurement<br>(raw area temperature)"] --> O["observe()"]
    O --> H["history<br>raw transitions, capped,<br>gaps > 30 min skipped"]
    H --> I["identify_parameters<br>bounded least_squares,<br>prior-regularised"]
    I --> P["ThermalParams<br>(gain, loss)"]
    O --> K["Kalman filter<br>predict over previous valve/outdoor,<br>then update with the measurement"]
    P --> K
    K --> ET["estimated_temperature"]
    ET --> V["optimize_valve<br>receding horizon,<br>bounded scalar minimise"]
    P --> V
    F["hourly forecast<br>(preconditioning)"] -.-> V
    V --> W["valve %<br>clamped to 0–100"]
```

## Thermal model

The model of a room is linear and first-order (one RC node):

```
dT/dt = gain·u − loss·(T − outdoor)
```

`u` ∈ [0, 1] is the valve opening. In discrete steps
(`control/mpc/model.py: predict_step`):

```
T[n+1] = T[n] + dt · (gain·valve − loss·(T[n] − outdoor))
```

- `gain` (K/min): how fast a fully open valve heats the room.
- `loss` (1/min): how fast the room loses heat, relative to the difference between the
  room and the outdoor temperature.

The model does not include the sun or the temperature of the water.

### Assumption: constant supply temperature

`gain` is one constant, so the model assumes that one valve opening always gives the same
heat. This is correct if the water temperature is constant. It is **not** correct for a
**weather-compensated** system (district heating, or a condensing boiler with an
outdoor-reset curve). There the water is hotter in cold weather.

In such a system:

- The room still reaches its target, because each cycle uses a new measurement. The fit
  uses recent samples only, so it follows slow changes of the water temperature.
- The fit puts part of the extra heat into a wrong `loss`, `model_error` is higher, and
  preconditioning is less accurate.
- When the water temperature changes quickly, the room can go over or under the target
  for a short time.

The [poor-fit repair notice](../reference/troubleshooting.md#repairs) shows when a model
does not fit. `offset` mode is then usually better. A model that includes the water
temperature, `k·valve·(supply − room)`, is possible future work
([ADR-0004](../decisions/0004-trv-calibration-mpc.md)).

## System identification

`identify_parameters` (`control/mpc/model.py`) fits `(gain, loss)` to the recent
`(t, T, u, T_out)` samples with `scipy.optimize.least_squares`.

- **Priors.** The residuals also contain `_PRIOR_WEIGHT · (gain − prior.gain)` and
  `_PRIOR_WEIGHT · (loss − prior.loss)`. With few or bad samples, the result thus stays
  near the defaults (`DEFAULT_GAIN`, `DEFAULT_LOSS`). With fewer than `MIN_SAMPLES` (6)
  samples, the function returns the prior.
- **Bounds.** `MAX_GAIN` is 2.0 K/min and `MAX_LOSS` is 1.0 /min. No real room is that
  fast, so a higher value means bad data. The bounds also prevent an overflow in the
  optimiser. The start value `x0` is limited to the bounds, because a restored prior can
  be outside them.
- **Failed fits.** If `result.success` is false or a value is not finite, the last good
  parameters stay.

Two values show the quality of the fit:

- `MpcController.fit_rmse()` is the RMS error in K per step.
- `MpcController.relative_fit_error()` divides this error by the RMS of the measured
  changes. `0` is a perfect fit, and about `1` is no better than a guess of no change. It
  is `None` if there are too few samples or the temperature does not change. A value of
  `MPC_POOR_FIT_RATIO` (`0.8`) or more for 24 hours raises the poor-fit repair notice.

They are attributes of the `<trv>_mpc_learning_status` sensor (`model_error`,
`relative_fit_error`) and part of the diagnostics download.

## Kalman observer

`MpcController.observe()` uses a scalar Kalman filter (`control/mpc/observer.py`):

- `predict(state, valve, outdoor, params, dt)` moves the estimate forward with
  `predict_step` and the *previous* valve and outdoor values. It also moves the variance
  forward (`jac = 1 − dt·loss`) and adds `PROCESS_VAR` (0.01).
- `update(state, measurement)` corrects the estimate with the gain
  `variance / (variance + MEASUREMENT_VAR)`. `MEASUREMENT_VAR` is 0.04.
- The variance is limited to `MAX_VARIANCE` (25.0). At this limit, the filter uses almost
  only the new measurement (gain about 0.998). Without a limit, a long gap or a damaged
  store could make the filter unstable.

The optimiser starts from the filtered `estimated_temperature`.

!!! note "Raw samples for identification"

    System identification uses the **raw** samples. If it used the filter output, the
    model would learn from its own predictions.

### Gap re-anchoring

A sample after a gap longer than `MAX_SAMPLE_DT_MIN` (30 min, for example after a restart)
says nothing about the effect of the valve, and its large `dt` makes the fit worse. The
sample is not used for learning. The filter starts again from the new measurement, with
the variance `MEASUREMENT_VAR`. Values that are not finite are ignored.

## Receding-horizon optimizer

The target is a **sensor** temperature. The engine stops at `heat_target` in
feels-like degrees, so `control/comfort.py: dry_bulb_temperature` converts it first:
at 42 % humidity and an influence of 0.5, 20.3 °C feels-like is 20.6 °C on the
sensor. Without this, the valve shuts too early in a dry room and the call for heat
does not end.

`optimize_valve` (`control/mpc/optimizer.py`) uses a bounded SciPy minimiser. It minimises
the squared distance to the target over the next `DEFAULT_HORIZON` steps (6, about 6
minutes), with an optional penalty for the valve opening. It calculates one opening for the
whole horizon, because a TRV keeps its opening until the next command.

`outdoor` is one value or a series. If the series is too short, the last value repeats.
The final opening is always limited to 0 to 100 %.

When the room needs no heat, the valve gets **0%** (see
[Device control](device-control.md#trv-controller-mpc-offset-target)).

## Forecast preconditioning

This feature is optional (`forecast_preconditioning` switch, `mpc` mode only). Normally the
optimiser plans with the current outdoor temperature. With the switch on:

1. The coordinator gets the hourly forecast with `weather.get_forecasts`, at most every
   `PRECONDITION_FORECAST_REFRESH_SECONDS`.
2. `control/forecast.py: expand_forecast` interpolates it to one value per step, for
   `preconditioning_horizon` hours and not more than `PRECONDITION_MAX_STEPS`.
3. `preconditioned_valve_pct` (`control/mpc/controller.py`) calculates the opening with the
   current temperature and with the forecast, and uses the larger one:

```
commanded = max(react-to-now valve, forecast valve)
```

The forecast can thus only add heat. A warm forecast never makes the room cold now. If the
forecast is not available, the optimiser uses the current temperature. A missing weather
entity raises a repair notice.

## Persistence

A coordinator `Store` keeps the learned parameters, the samples and the filter state. See
[Persistence](persistence.md).

## Numerical hardening summary

- The fit has physical bounds (`MAX_GAIN`, `MAX_LOSS`) and keeps the prior if the solver
  fails or a result is not finite.
- The filter variance is limited to `MAX_VARIANCE`.
- Values that are not finite are ignored. After a gap longer than `MAX_SAMPLE_DT_MIN`, the
  filter starts again.
- Restored state is checked: parameters are limited to the bounds, bad samples are removed,
  and the variance is limited. Python `json` accepts NaN and Infinity, so a damaged store
  can contain them.
- The valve opening is always limited to 0 to 100 %.

Next: [Device control](device-control.md)
