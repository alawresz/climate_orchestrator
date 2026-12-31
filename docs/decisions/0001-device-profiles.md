# ADR-0001: Device profiles for hardware quirks

**Status:** Accepted
**Date:** 2026-06

## Context

Climate Orchestrator controls every device with one `ClimateAdapter`
(`devices/adapter.py`). It expects a standard Home Assistant `climate` entity: the room
temperature is in `current_temperature`, the setpoint is in `temperature`, and `hvac_modes`,
`min_temp`, `max_temp` and `target_temp_step` are correct. It always sends the mode first and
then the temperature. The code in `devices/trv.py` finds the `valve_opening_degree` and
`local_temperature_calibration` numbers with configurable *name hints*.

This is sufficient for the SONOFF TRVZB, but other devices can be different, and there is **no
place for such a difference**:

- **Read:** the room temperature is in another attribute, or `hvac_action` is not reliable.
- **Capabilities:** the device reports wrong `hvac_modes` or a wrong `min`, `max` or `step`.
- **Write:** the device needs the mode *after* the temperature, a delay between the calls, or a
  mode change to accept a calibration. Or it ignores a setpoint while it is off.
- **Discovery:** the valve or calibration number has another name.

Now the only solution is an `if manufacturer == …` in the adapter or the coordinator. Nothing
reads `manufacturer` or `model` from the device registry.

## Decision

Add a **`DeviceProfile`** value object. It is found for each entity by
`(platform, manufacturer, model)` from the device registry. The `ClimateAdapter` uses it to
read values, to find capabilities and for the name hints. Start with one **generic** profile
that does the same as the current code, which the existing tests check. A difference of a
device is then data in a profile (or a pure function, if necessary), and the adapter and the
coordinator do not change.

## Options Considered

### Option A: Status quo (per-device `if` branches as needed)

| Dimension        | Assessment                                     |
| ---------------- | ---------------------------------------------- |
| Complexity       | Low now, high later                            |
| Cost             | Zero upfront                                   |
| Scalability      | Poor: special cases in adapter and coordinator |
| Team familiarity | High                                           |

**Pros:** nothing to build now.
**Cons:** every new device changes shared control code; no model identification.

### Option B: `DeviceProfile`, generic only, more profiles when necessary (chosen)

| Dimension        | Assessment                                   |
| ---------------- | -------------------------------------------- |
| Complexity       | Low–medium                                   |
| Cost             | One small module and a change in the adapter |
| Scalability      | Good: new hardware is a new profile          |
| Team familiarity | High                                         |

**Pros:** no change in behaviour; each difference is in one place and has its own tests; new
hardware does not change the coordinator.
**Cons:** one more step in each read, and one more concept.

### Option C: Per-model registry with IO hooks, up front

| Dimension        | Assessment                |
| ---------------- | ------------------------- |
| Complexity       | High                      |
| Cost             | Large, mostly speculative |
| Scalability      | Excellent                 |
| Team familiarity | Medium                    |

**Pros:** the most flexible.
**Cons:** code for devices that we do not have; hooks with I/O are more difficult to test; made
for projects with many contributors.

## Trade-off Analysis

C is useful only if many contributors add devices. This project has one maintainer and one
device family. With B, new hardware also needs only a new profile, and B costs much less. The
write hook of C (`override_set_*`) can come later as a pure function (phase 4), when a device
needs it.

## Consequences

- **Easier:** a new device with other attributes, capabilities or names needs a new
  `DeviceProfile` and a matcher.
- **Easier:** the integration knows the manufacturer and the model, so diagnostics and repair
  notices for one model are possible later.
- **Harder:** one more step to understand in the device code.
- **To revisit:** when a device needs another *write* sequence, add a pure write hook to
  `DeviceProfile` and use it in `ClimateAdapter.apply`.

## Action Items

1. [x] Phase 1: `devices/profiles.py`: `DeviceProfile` value object, the
   generic profile (today's read/capabilities/hints), and the resolver; route
   `ClimateAdapter` through it. Behaviour-preserving.
2. [x] Phase 2: extract a concrete `SONOFF_TRVZB` profile matched by
   manufacturer/model; route the coordinator's valve/calibration hint
   resolution through the device's profile (global config hints stay as the
   fallback).
3. [x] Phase 3: contributor guide: *Adding hardware support*.
4. [ ] Phase 4 (deferred): pure write-strategy hook, added when a real device
   needs it.
