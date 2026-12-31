# ADR-0002: A pure, Home Assistant-free control core

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

Most of the integration is numerical code: the comfort formulas, the hysteresis, the adaptive
shift, the MPC model and optimiser, the setpoint throttle and the slope. An error in this code
(a wrong sign, a wrong `dt`, a wrong band edge) is easy to make. A type checker does not find
it, and an integration test finds it only by chance.

Home Assistant code is more difficult to test. It needs an event loop, a `hass` instance, the
registries and `pytest-homeassistant-custom-component`. If the calculations are mixed with
`hass.states.get` and service calls, each test of a formula needs that full setup.

## Decision

The **`control/` package and `devices/model.py` import nothing from Home Assistant**. They use
plain values and dataclasses (`Band`, `DeviceDecision`, `DeviceCommand`,
`AdapterCapabilities` and others). All I/O (states, services, registries, timers) is in the
coordinator, the entity platforms and `devices/adapter.py`.

This makes two types of test possible:

- **Mutation tests** (`mutmut`) run on `control/` only. They are fast, because they do not need
  Home Assistant.
- **Snapshot tests** compare the exact results of the comfort and adaptive formulas
  (`tests/unit/snapshots/`).

## Options Considered

### Option A: Math inline in the coordinator/entities (chosen against)

**Pros:** fewer modules; no mapping layer between HA state and pure inputs.
**Cons:** every test of a formula needs Home Assistant; mutation and snapshot tests are not
practical.

### Option B: Pure control core, I/O at the edges (chosen)

**Pros:** the code with the highest risk is the easiest to test; mutation and snapshot tests
are fast; it is clear which code decides and which code does I/O.
**Cons:** the coordinator must convert Home Assistant states to inputs and outputs to service
calls; developers must follow the rule.

## Consequences

- **Easier:** reliable tests of the formulas. A change in the Home Assistant code cannot change
  a decision.
- **Harder:** contributors must not import `homeassistant` in `control/`. An import linter can
  check this later.
- **Related:** [ADR-0001](0001-device-profiles.md) uses pure value objects for devices for the
  same reason.
