# ADR-0006: Version and packaging gates

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

Three version settings of this project look wrong, but each one has a reason:

- `pyproject.toml` declares `requires-python = ">=3.14.2"`.
- ruff is pinned to `target-version = "py313"`.
- `pyproject`'s own `version` is frozen at `"0.0.0"`, while `manifest.json`
  carries the real, release-stamped version and `hacs.json` pins HA `2025.2.0`.

This ADR records the reasons, so that nobody "corrects" the settings.

## Decision

**1. `requires-python >=3.14.2,<3.15` applies to development only.** `uv` uses it to resolve the
lockfile for the Python version of the maintainer (3.14). Users install a zip of
`custom_components/…` **without packaging metadata**, so nothing reads `requires-python` there.

The **upper limit is necessary**. Without it, `uv` and Dependabot also resolve for
`python >= 3.15`. No Home Assistant version supports that, because it pins conflicting `aiohttp`
versions, so the resolution fails. `uv lock` still works, but **Dependabot stops**: it reports
"can't resolve your Python dependency files" and opens no *security* updates (this blocked the
updates for pyjwt and cryptography). For Python 3.15, increase both limits together.

**2. `target-version = "py313"` of ruff is the real minimum for users.** Nothing checks the Python
version at installation, so only the linter makes sure that the code runs on the oldest supported
Home Assistant. HA 2025.2 uses Python 3.13. For the same reason,
`from __future__ import annotations` is necessary in every module.

**3. `pyproject` version frozen at `0.0.0`; python-semantic-release stamps only
`manifest.json`.** `manifest.json` is what HA and HACS read, and the git tag is
the source of truth. If PSR also bumped `pyproject`'s version, every release
would change the virtual-root version recorded in `uv.lock` and invalidate it
(`uv lock --check` fails in CI). Freezing `pyproject` at `0.0.0` and pointing
PSR's `version_variables` solely at `manifest.json` keeps the lockfile stable
across releases.

**4. The minimum Home Assistant version is 2025.2**, because of
[ADR-0003](0003-area-sensor-resolution.md) (`area.temperature_entity_id`). It is in `hacs.json`,
and a CI workflow runs the tests with it.

## Consequences

- **Do not** make `requires-python` equal to the ruff target, remove its upper limit, or set the
  `pyproject` version to the version in `manifest.json`. Each of these breaks the lockfile, the
  security updates from Dependabot, or the minimum version.
- The minimum version for users is in `hacs.json`, the ruff target and the CI workflow, **not** in
  `requires-python`.
- To increase the minimum, change `hacs.json`, the version in the CI workflow, and the ruff target
  if the Python version changes.

## Update (2026-12): the HA floor is 2026.3

This replaces the 2025.2 floor and the `py313` target above, and the 2025.2 floor
in [ADR-0003](0003-area-sensor-resolution.md) and
[ADR-0005](0005-store-schema-versioning.md).

- **Overlapping control cycles.** Before HA 2025.11,
  `DataUpdateCoordinator.async_refresh` takes no lock. Two cycles can run at the
  same time, and each one writes the same valve or calibration value. Each extra
  write costs TRV battery.
- **One Python version.** HA 2026.3 is the first release that requires Python
  3.14, so the source target and the dev interpreter are now the same.
- **Downgrade signal.** `UnsupportedStorageVersionError` exists from HA 2026.3, so
  the import fallback in `persistence.py` is gone.

## Update (2026-12): the HA floor is 2026.11

This replaces the 2026.3 floor above.

- **The test package.** `pytest-homeassistant-custom-component` is discontinued. Its official
  replacement, `pytest-homeassistant`, starts at HA 2026.11. An older floor needs a second,
  dead test package, and two tests already failed on 2026.3.
- **Less compatibility code.** The `via_device` link, the climate property names without
  `native_`, and `voluptuous` are gone.
- **Effect on users.** HACS refuses to install a new version on a Home Assistant older than
  2026.11. Those users stay on 0.37.0.
