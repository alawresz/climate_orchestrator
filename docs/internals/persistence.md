# Persistence and restore

Learned state and settings stay after a restart. Short-term counters do not.

## Stores and what they hold

`LearnedStateStores` (`persistence.py`) has two versioned stores. The coordinator supplies
the data and restores it at startup. The stores hold:

- learned MPC parameters/observer state per device,
- the latched per-device demand,
- the self-tuning AC bias per device,
- the running-mean outdoor temperature (rmot),
- the last valve-maintenance timestamp, and
- the last decimal reading per Aqara FP300 (see
  [Sensing](sensing.md#readings-with-the-decimals-cut-off)).

The entities restore the rest themselves (`RestoreNumber` and `RestoreEntity`):

- all numbers, switches and selects;
- the mode, preset and manual band of the master;
- the `room_enabled` flag of each room, and whether the room left the boost of the master;
- an active [boost](../guides/comfort-features.md#boost) of the master or of a room, with
  its original end time.

The climate entities use extra restore data and not their state, for three reasons:

- The targets in the state contain the boost and the adaptive cooling shift. A restore from
  them would make the boost permanent and add the shift again at each restart.
- While the master is off, each room entity also shows `off`, so the state would turn rooms
  off by mistake.
- While an entity is unavailable, Home Assistant removes its mode and its attributes.

The master reads its old state only if there is no extra data, which is the first start after
an upgrade from release 0.36 or older.

Control is paused (`coordinator.control_paused`) until all entities are restored, and while
they unload. Before that, the master reads as `off`, and each reload would stop the devices
that run. Setup ends with one full control cycle.

These are *not* persisted:

- the samples for the runtime and cycles-per-hour diagnostics;
- a [manual override](../guides/how-it-controls.md#manual-override-takeover). After a
  restart, the integration controls all devices again.

## The user's TRV numbers

`devices/original_numbers.py: OriginalNumbers` has its own store
(`climate_orchestrator.<entry>.trv_numbers`). It saves the value of a TRV number
before the first write, and that save is immediate. The learned-state stores do not
fit: their saves are delayed, and they discard data that they do not recognise. A
value that is lost here cannot be learned again.

- Each control cycle writes back every saved number that the current calibration
  mode does not control. This one rule covers a mode change, a TRV that was removed
  from the options, and a restart during valve maintenance.
- The rule does not run until the calibration-mode select is restored. Before that,
  the mode reads as `target`, and each restart would move every MPC valve.
- Home Assistant drops a write to an unavailable entity without an error. Such a
  number stays saved until it is available again.
- `async_remove_entry` writes back all values, and logs a warning with the names of
  the numbers that it could not write.
- If learned state exists but this store does not, an older release may have written
  to the TRV already. The valve limits then become 100 and the calibration 0,
  because a closed MPC valve must not count as the user's value.

## Schema versioning

The integration can learn this state again in some hours. `_LearnedStateStore`
(`persistence.py`) thus discards data in a format that it does not know, and the setup
never fails because of it:

- **Same major version, other minor version:** the data is read. The loaders check each
  field.
- **Older major version:** `_async_migrate_func` returns `{}` and logs a warning.
- **Newer major version (after a downgrade):** `Store` raises
  `UnsupportedStorageVersionError`, and `LearnedStateStores._load` discards the data.

## Flash-wear rate limiting

Learned state changes in every cycle. To protect SD cards, `_maybe_persist()` saves it at
most every `_PERSIST_INTERVAL` (15 min), and only if it changed. A pending save is written
at unload and shutdown.

## Background-task lifecycle

The coordinator starts all background work (refreshes, saves, valve maintenance) with its
`_background()` helper, which uses `ConfigEntry.async_create_background_task`. Home
Assistant thus cancels these tasks at unload.

## Restore semantics and bounded runtime state

Restored data is checked before use (for MPC, see the
[numerical hardening summary](mpc.md#numerical-hardening-summary)). Runtime state has
limits:

- **Removed devices:** the restore ignores devices that are not managed. Otherwise their
  data would stay in the store forever.
- **Window timers:** each cycle removes the timers of areas that no longer exist.
- **Forecast:** at most `_FORECAST_MAX_HOURS` hours are kept.
- **Slope samples:** the deque has a `maxlen`.
