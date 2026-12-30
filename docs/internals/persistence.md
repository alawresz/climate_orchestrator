# Persistence and restore

Learned and latched state survives restarts; transient counters deliberately
do not. Persistence is managed by `LearnedStateStores` (schema-versioned,
flash-wear-aware, and bounded), with the payloads supplied by the
coordinator.

## Stores and what they hold

`persistence.py`'s `LearnedStateStores` owns the entry's two versioned
stores and their write discipline (rate limiting, payload dedupe,
downgrade-safe loads); the coordinator supplies the payloads and maps
restored data back onto runtime state. The stores hold:

- learned MPC parameters/observer state per device,
- the latched per-device demand,
- the self-tuning AC bias per device,
- the running-mean outdoor temperature (rmot),
- the last valve-maintenance timestamp, and
- the last decimal reading per Aqara FP300 (see
  [Sensing](sensing.md#readings-with-the-decimals-cut-off)).

All of it is restored on startup with safe priors. Beyond the store, every
tunable persists via `RestoreNumber`/`RestoreEntity` and re-runs control on
change, and the whole-home `climate` entity restores its mode, preset, and
manual band across restarts (`RestoreEntity`) — a restart no longer silently
turns the system off. An active [boost](../guides/comfort-features.md#boost)
also resumes: its deadline, direction, and the preset to revert to ride along
as restored attributes, so a restart mid-boost keeps the original end time.

What is *not* persisted: the rolling runtime/cycle samples behind the
per-device runtime and cycles-per-hour diagnostics are transient and reset on
restart, the per-AC adaptive-bias accumulator's in-memory component re-learns
in minutes, and a [manual-override
takeover](../guides/how-it-controls.md#manual-override-takeover) deliberately
does not survive a restart — its deadline lives on the monotonic clock, and
after a restart reasserting the configured band is the safer default.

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

The store subclass `_LearnedStateStore` (`persistence.py`) carries explicit
schema-migration semantics. Everything persisted is re-learnable in hours, so
the migration policy is deliberately blunt: a payload whose schema we don't
positively recognise is discarded rather than risk a mis-read.

- **Same-major minor drift** reads forward-compatibly (loaders validate
  field-by-field anyway).
- **An unknown older major** is discarded by the migrate hook
  (`_async_migrate_func` returns `{}` with a warning).
- **A newer major** (the downgrade case) is discarded too. `Store` raises
  `UnsupportedStorageVersionError` before any hook runs (caught in
  `LearnedStateStores._load`).

Learned state is always re-learnable, so no schema surprise can fail setup.

## Flash-wear rate limiting

Learned state (MPC history, the running-mean-outdoor EMA, bias integrals) moves
continuously, so per-cycle delay-saves would mean a write every ~90 s forever
on SD-card boxes. Instead, `_maybe_persist()` schedules a save at most every
`_PERSIST_INTERVAL` (15 min) and only when the payload actually changed.
Unload/shutdown flushes whatever the limiter was holding back.

## Background-task lifecycle

Fire-and-forget work (debounced refreshes, store saves, auto valve maintenance)
is spawned exclusively via the coordinator's `_background()` helper —
`ConfigEntry.async_create_background_task` — so every task is tracked by the
entry and cancelled on unload; nothing outlives the coordinator.

## Restore semantics and bounded runtime state

Restored payloads are validated before use (see the
[MPC numerical hardening summary](mpc.md#numerical-hardening-summary) for the
per-controller checks), and runtime state is bounded:

- **Store eviction of unmanaged entities:** store restore filters to
  currently-managed entities — a removed device's keys would otherwise cycle
  store→runtime→store forever.
- **Window-timer pruning:** per-area window timers are pruned each cycle
  against the live snapshot.
- **Forecast cap:** the hourly forecast cache is capped
  (`_FORECAST_MAX_HOURS`).
- **Slope samples:** the slope sample deque has a hard `maxlen`.

Next: [Testing](../project/testing.md) — how all of this is verified.
