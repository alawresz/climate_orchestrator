# ADR-0011: Offset-backed per-area climate entities

**Status:** Accepted
**Date:** 2026-12

## Context

Climate Orchestrator has one `climate.climate_orchestrator` entity on one hub device. The
only setting per room is the `<area> band offset` number, also on the hub device. In a home
with many rooms, this has three problems:

1. **The hub page is full.** The offset numbers of all rooms are between about 20 global
   settings.
2. **There is no control per room.** Users cannot put a thermostat card on a room dashboard,
   control a room by voice, turn off an unused room, or boost one cold room.
3. **Diagnostics are not grouped by room.** The sensors of all TRVs and ACs are on the hub
   device.

Independent `climate` entities per room, each with its own presets and setpoints, would cause a
sync problem. If a room has a fixed setpoint of 22 °C, it is not clear what happens when the
master changes from `Home` to `Away`. Climate Group Helper needs four sync modes for this
(Mirror, Lock, Master, Adopt). There would also be three levels that can disagree: the master,
the room entity, and a manual change on the TRV.

## Decision

Add **one `climate` entity per managed Home Assistant area**, on a **child device per area**. It
is on by default. The option `expose_area_climates` turns it off.

`climate.climate_orchestrator` stays the **only source** for the mode, the preset, the band and
the guards. A room entity shows the band of the master plus the band offset of the area. It is
not an independent thermostat.

### Devices and entities

- **Hub device** (`identifiers={(DOMAIN, entry_id)}`): the master, all global settings and
  sensors, and the diagnostics of devices without an area.
- **Area device** (`identifiers={(DOMAIN, f"{entry_id}_area_{area_id}")}`). It has
  `suggested_area=area_name` and a link to the hub: `via_device_id` on newer Home Assistant
  versions, and `via_device` on 2026.3. Its name is `f"{area_name} Thermostat"`, because the
  friendly name, which HomeKit and notifications use, does not contain the area. Newer versions
  also put the area before a generated entity ID, so the entities suggest their own ID. It has:
    - **The room climate entity** (`unique_id=f"{entry_id}_area_climate_{area_id}"`). With
      `_attr_name=None`, its ID does not collide with a physical entity such as
      `climate.kitchen`.
    - **The band offset number** (`SmartClimateAreaOffsetNumber`). It keeps its `unique_id`, so
      existing automations continue to work. It uses the same offset as the climate entity, and
      it is the easiest way to set the offset back to 0.
    - **The diagnostics** of the devices in the area, also with the same `unique_id`s.
- **Cleanup:** `_async_remove_retired_entities` removes the entities and the device of an area
  that has no managed devices, or of all areas if the option is off.

### Room climate entity

- **Capabilities** come from the devices in the area:

    | Devices in the area                      | `hvac_modes`       | Setpoints |
    | ---------------------------------------- | ------------------ | --------- |
    | TRV only                                 | `[OFF, HEAT]`      | one       |
    | AC only, without heating assist          | `[OFF, COOL]`      | one       |
    | TRV and AC, or an AC with heating assist | `[OFF, HEAT_COOL]` | two       |

    Fan and swing are available if an AC in the area has them, and apply to that area only.

- **Setpoints:**

    - The entity shows the displayed band of the master (with the adaptive cooling shift) plus
      the offset and the room boost, within `[MIN_TEMP, MAX_TEMP]`.
    - `set_temperature` stores the difference between the new target and the displayed band of the
      master without a boost as the `band_offset`. The adaptive shift and the boost thus do not
      become part of the offset. The value is rounded to `TARGET_TEMP_STEP` and limited to
      ±`AREA_BAND_OFFSET_LIMIT`. If the master is in boost, the room leaves that boost.
    - With two setpoints, a change of one moves both by the same amount, so the neutral zone keeps
      its size. A change of both uses the mean.
    - A room without an area reading rejects a new target, because the engine does not apply the
      offset to the home average. A room with a disabled offset number also rejects it, because that
      number stores the offset.
    - The room stores an offset and not a temperature, so it follows each preset change of the
      master.

- **Mode:**

    - Each room has a `room_enabled` flag (default `True`). It is restored from extra data, because
      an unavailable entity loses its attributes.
    - The room shows `OFF` if the master is off or `room_enabled` is `False`.
    - `OFF` stops heating, cooling and dry mode in the area with the reason `"room_off"`. **Frost
      protection still runs**, because the engine checks it first. The sensors of the area do not
      count in the home average.
    - To turn a room on while the master is off sets `room_enabled` and then raises a translated
      `ServiceValidationError`. Without the error, the room would show `OFF` without a reason. One
      call can turn on the master and its rooms in any order, so the check runs at the end of the
      call.

- **Preset:** rooms do not have `home`, `sleep`, `away` or `manual`. If boost is selected in the
  options, a room has `follow_master` and `boost`. A room boost uses `boost_offset` and
  `boost_duration` for that room only. It replaces a boost of the whole home in that room. The
  engine uses only the reading of that room, so that the boost stops at its target.

- **State:**

    - `current_temperature` is the feels-like or plain temperature of the area, or the home average
      if the area has no sensor.
    - `hvac_action` uses the devices in the area only. It shows `HEATING` if frost protection runs
      while the room is off.
    - The attributes include `band_offset`, `master_preset`, `room_enabled`, `action_reason` and
      `temperature_source` (`area` or `home_fallback`). They show, for example, when the home
      average starts a device in a comfortable room.

- **Manual overrides:** a change on a room entity ends the overrides in that area only. A change on
  the master ends all of them.

### Control core

The pure core ([ADR-0002](0002-pure-control-core.md)) changes very little:

- `DeviceInput` gets `room_off: bool = False`.
- `decide()` returns `IDLE` with the reason `"room_off"` directly after the frost protection check.
- A room boost moves the band of that area in the coordinator, with the same function as the master.
  It does not change the stored `band_offset`.

## Options Considered

| Option                                              | Pros                                                                                       | Cons                                                                                                  |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------- |
| A: Keep only the offset numbers on the hub          | Nothing to sync; few entities                                                              | Full hub page; no room card, voice control, room off or room boost                                    |
| B: Independent room entities and sync modes         | Schedules and fixed setpoints per room                                                     | Sync problem between master and rooms; preset changes are not clear                                   |
| C: Room entities that store only an offset (chosen) | Room cards, voice control, room off and room boost; presets still work; no breaking change | Both setpoints of a room move together; the home average can start a room that is already comfortable |

## Trade-off Analysis

Option A does not support room dashboards and voice control, which many users want. Option B needs
sync logic and makes it difficult to see why a device runs. It is also against the main idea of the
integration, one thermostat for the whole house.

Option C keeps one band for the house. A room entity only changes the existing `band_offset`, so
presets, adaptive cooling and the offset limits work without changes.

## Consequences

- **Easier:** room dashboards, voice control per room, turning off an unused room, boosting one room,
  and a shorter hub page.
- **Harder:** the integration must remove entities and devices when a TRV or AC moves to another area.
  A change of the offset must start only one control cycle, from the climate entity and from the
  number.
- **No breaking change:** all `unique_id`s stay the same. Only the device of the entity changes.
- **Tests:** the order of `room_off` and frost protection, the offset calculation, the room boost, the
  error while the master is off, the cleanup, and the device structure.

## Action Items

1. [x] Add `room_off` to `DeviceInput` and `control/engine.py`, and its text to `strings.json`.
2. [x] Add `area_device_info()` in `entity.py`, and move the offset number and the diagnostics to the
   area device.
3. [x] Add `SmartClimateAreaClimateEntity` in `climate.py`.
4. [x] Add functions to the coordinator for the offset, room off, room boost and overrides per area.
5. [x] Add `expose_area_climates` to `config_flow.py`, and the cleanup to `__init__.py`.
6. [x] Update the docs.
