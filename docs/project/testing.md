# Testing

The control code has unit, property, snapshot and mutation tests. The Home Assistant code
has integration tests with `pytest-homeassistant-custom-component`.

## Layout

| Path                             | Content                                                          |
| -------------------------------- | ---------------------------------------------------------------- |
| `tests/unit/`                    | Tests without Home Assistant, in the same folders as the package |
| `tests/unit/control/builders.py` | Functions that build engine inputs                               |
| `tests/ha/`                      | Tests with the `hass` fixture                                    |
| `tests/ha/conftest.py`           | Home Assistant fixtures                                          |
| `tests/ha/helpers.py`            | Setup helpers and access to coordinator internals                |
| `tests/conftest.py`              | Shared constants                                                 |

A test must not use `coordinator._*` directly. Use the functions in `tests/ha/helpers.py`
(`runtime`, `set_maintenance_clock`, `window_timers`, `rmot`, `forecast_cache`,
`expire_startup_grace` and others). If the coordinator changes, only that file must change.
The ruff rule `SLF001` checks this, with `helpers.py` as the only exception.

## What is tested

- **Pure functions:** comfort index and dew point against reference tables, the hysteresis,
  sensor averages, and MPC on simulated rooms.
- **Engine:** the order of the guards, no heating and cooling at the same time, and the early
  stop near the opposite edge.
- **Adapter:** the correct service calls for TRVs and ACs, within the capabilities and the
  range of the device.
- **Integration:** the config flow, entity snapshots, control after a change of a setting,
  and the restore after a restart.
- **Failures:** if a device or sensor is offline or a call fails, the other devices continue,
  and the learned state stays.
- **Regression:** recorded sensor data runs through the engine to find changes in behaviour.

## Property tests (Hypothesis)

Hypothesis checks rules that must be true for all inputs, for example that a device never
heats and cools at the same time. CI uses `HYPOTHESIS_PROFILE=ci` (from
`tests/conftest.py`), which has no deadline, because slow CI runners would cause false
failures.

## Snapshot tests (syrupy)

**syrupy** stores the expected entity states, the diagnostics, and the exact results of the
comfort and adaptive cooling formulas (`tests/unit/test_snapshot_regression.py`). After an
intended change, run `pytest --snapshot-update` and check the diff.

## Coverage gate

CI fails if line and branch coverage is below 97%. To check it locally, run:

```bash
uv run pytest --cov=custom_components/climate_orchestrator
```

Coverage is not in `addopts` in `pyproject.toml`, because the 97% limit would then also fail
runs of one file and the runs of mutmut. `codecov.yml` only groups the results for display.

## Mutation testing (mutmut)

A test can run a line and still not see a wrong sign in a formula. **mutmut** makes small
changes (mutants) in the control code and reports each one that no test finds.

- **Scope** (`[tool.mutmut]` in `pyproject.toml`): only `control/` is changed, and only
  `tests/unit/` runs, because those tests are fast. `also_copy` contains the whole package,
  because `control/` imports from it.

- **Run it:**

    ```bash
    uv run mutmut run
    uv run mutmut results
    ```

    On macOS 13.2 or newer, mutmut crashes
    ([boxed/mutmut#446](https://github.com/boxed/mutmut/issues/446)). Use a Linux container:

    ```bash
    docker run --rm -v "$PWD":/app -w /app ghcr.io/astral-sh/uv:python3.14-trixie \
      sh -c "uv sync --dev && uv run mutmut run; uv run mutmut results"
    ```

- **Check each surviving mutant** with `uv run mutmut show <id>`. If it changes behaviour,
  write a test that finds it. If it does not, add it to the list below with the reason.

## Accepted survivors

The last recorded run had **845 mutants, of which 25 survived**. The numbers change when
`control/` or the dependencies change. A survivor that is **not** in this list needs a new
test or a new entry. The full names start with
`custom_components.climate_orchestrator.control.`.

| Module / mutants                                                                   | Count | Why they survive                                                                                              |
| ---------------------------------------------------------------------------------- | ----- | ------------------------------------------------------------------------------------------------------------- |
| `mpc.controller`: `compute_valve_pct__mutmut_1`                                    | 1     | Changes the default `max_opening_pct=100.0` to `101.0`. The final limit of 0 to 100 gives the same result.    |
| `mpc.optimizer`: `_rollout_cost__mutmut_3`, `optimize_valve__mutmut_{1,2,8,11,31}` | 6     | Changes to defaults (`horizon`, `effort_weight`, `max_opening`) and bounds that give the same limited output. |
| `slope`: `temperature_slope_per_min__mutmut_{10,22,23,26,29,30}`                   | 6     | Other forms of the least-squares sums with the same result.                                                   |
| `comfort`: `effective_temperature__mutmut_{1,2}`                                   | 2     | Other forms of the blend formula with the same result.                                                        |
| `adaptive_bias`: `update_bias_integral__mutmut_{1,2}`                              | 2     | Changes to the default of `decay`.                                                                            |
| `adaptive_comfort`: `cool_edge_shift__mutmut_{3,5}`                                | 2     | The limits of the output give the same result.                                                                |
| `engine`: `decide__mutmut_{84,118}`                                                | 2     | Another order of independent guard checks with the same decision.                                             |
| `runtime_stats`: `runtime_fraction__mutmut_{28,40}`                                | 2     | Other forms of the boundary checks with the same fractions.                                                   |
| `hysteresis`: `evaluate_demand__mutmut_1`                                          | 1     | Change to a default.                                                                                          |
| `forecast`: `expand_forecast__mutmut_4`                                            | 1     | Another form of the interpolation with the same series.                                                       |

!!! note

    The number in a mutant name is its position in the function. If you edit a function,
    its mutants get new numbers. Check them again, because a survivor with a new number can
    also be a new problem.

Next: [Tooling](tooling.md)
