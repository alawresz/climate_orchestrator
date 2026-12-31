# ADR-0005: Store schema versioning with downgrade-safe discard

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

The integration saves learned state in a Home Assistant `Store` (`persistence.py`): the MPC
models, the running mean of the outdoor temperature, the AC bias, the demand and the time of the
last valve maintenance. The format can change between versions. After an upgrade the saved data
can be too old, and after a downgrade it can be too *new*.

Wrong data is worse than no data, because it gives MPC or the AC bias a wrong start. All of this
state can be **learned again in some hours**.

## Decision

The stores have a version (`STORE_VERSION`). Data in an unknown format is **discarded** and
learned again. There are no migrations.

- **Same major version, other minor version:** the data is read, and each field is checked.
- **Older major version:** the migrate hook returns `{}` and logs a warning.
- **Newer major version (downgrade):** on HA ≥ 2026.3 `Store` raises
  `UnsupportedStorageVersionError` *before* any hook runs; we catch it and
  discard. On older HA there is no such signal, so `Store` routes the
  newer-major payload through the migrate hook, which discards it like any
  unknown major.

Because `UnsupportedStorageVersionError` only exists from HA 2026.3, its import
has a fallback class that is never raised, so the `except` clause also works on 2025.2. The
setup of the entry thus never fails because of saved data.

## Options Considered

| Option                                | Pros                                     | Cons                                                                                           |
| ------------------------------------- | ---------------------------------------- | ---------------------------------------------------------------------------------------------- |
| No versioning                         | Simplest                                 | A changed format gives control wrong start values                                              |
| Versioned + write real migrations     | Preserves learned state across upgrades  | Migration code for state that can be learned again in hours; does not help after a *downgrade* |
| Versioned + discard-on-doubt (chosen) | Setup never fails; no wrong data; simple | A schema change costs users a few hours of re-learning                                         |

## Consequences

- **Easier:** the format can change at any time, and a downgrade is safe.
- **Cost:** a new `STORE_VERSION` deletes the learned state of all users. Change it only if it is
  necessary.
- **Tests** cover all three cases, on both Home Assistant versions.
