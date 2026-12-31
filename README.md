# Climate Orchestrator

[![Release](https://img.shields.io/github/v/release/alawresz/climate_orchestrator?include_prereleases&sort=semver)](https://github.com/alawresz/climate_orchestrator/releases)
[![codecov](https://codecov.io/gh/alawresz/climate_orchestrator/graph/badge.svg)](https://codecov.io/gh/alawresz/climate_orchestrator)
[![CI](https://github.com/alawresz/climate_orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/alawresz/climate_orchestrator/actions/workflows/ci.yml)
[![Docs](https://github.com/alawresz/climate_orchestrator/actions/workflows/docs.yml/badge.svg)](https://alawresz.github.io/climate_orchestrator/)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/13105/badge)](https://www.bestpractices.dev/projects/13105)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/alawresz/climate_orchestrator/badge)](https://scorecard.dev/viewer/?uri=github.com/alawresz/climate_orchestrator)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

One thermostat for the whole house. You set one temperature range. Climate
Orchestrator then controls every radiator valve and air conditioner to keep each
room in that range, and it does not let heating and cooling run against each other.

Each device follows the temperature sensor in its own Home Assistant area and the
whole-home average. A hot room can thus start its AC when the rest of the house is
cool. Control uses a "feels-like" temperature that includes humidity. It stops for
open windows and mild weather, and it protects against frost. If a radiator valve
supports it, the integration can also learn how the room heats up and control the
valve opening directly.

You control the house with `climate.climate_orchestrator`. By default, each room also
gets its own thermostat entity. All settings are entities or fields in the UI. There
is no YAML configuration.

## Documentation

<a href="https://alawresz.github.io/climate_orchestrator/"><img src="https://img.shields.io/badge/Read_the_docs-268BBC?style=for-the-badge&logo=materialformkdocs&logoColor=white" alt="Read the docs" height="40"></a>

- [Getting started](https://alawresz.github.io/climate_orchestrator/latest/getting-started/introduction/):
  features, installation and first setup.
- [Guides and reference](https://alawresz.github.io/climate_orchestrator/latest/guides/how-it-controls/):
  how the control works, all entities and settings, services, automations and
  [troubleshooting](https://alawresz.github.io/climate_orchestrator/latest/reference/troubleshooting/).
- [Internals and project](https://alawresz.github.io/climate_orchestrator/latest/internals/architecture/):
  architecture, control model, MPC maths, tests, CI and releases.

## Installation

Via the [Marketplace](https://www.home-assistant.io/integrations/marketplace/)
(Home Assistant 2026.11 or newer) or [HACS](https://hacs.xyz/) (older versions):

[![Open your Home Assistant instance and open this repository in the Marketplace or HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=alawresz&repository=climate_orchestrator&category=integration)

1. Click the button above. It opens the Marketplace on Home Assistant 2026.11 or
   newer, and HACS on older versions. The Marketplace needs a GitHub connection
   to add this repository.
2. Install **Climate Orchestrator**. With HACS, also restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → Climate Orchestrator**
   and select your TRV and AC `climate` entities.

Assign each device to a Home Assistant **area**. Each area needs a temperature sensor
under **Settings → Areas → *Related sensors***. A humidity sensor is optional. For
manual installation, upgrades and removal, see
[Installation](https://alawresz.github.io/climate_orchestrator/latest/getting-started/installation/).
For each field in the setup form, see
[First setup](https://alawresz.github.io/climate_orchestrator/latest/getting-started/first-setup/).

## Features

- **One master thermostat, plus one per room.** The master holds the heating and
  cooling range and the presets. A room thermostat makes that room warmer or cooler,
  turns it off, or boosts it.
- **Room sensors.** A device starts when its room *or* the home average is out of
  range. It stops when both are back in range.
- **Feels-like control.** Humidity is part of the temperature that control uses. A
  dew-point guard can run the AC in dry mode.
- **AC setpoint bias that tunes itself**, and optional **MPC valve control** that
  learns each room. MPC can use the weather forecast to heat a room before a cold spell.
- **Guards** for open windows, frost, mild weather and a full AC condensate tank.
- **Manual changes are respected.** If you adjust a device by hand, the integration
  leaves it alone for a set time.
- **Diagnostics.** You get the reason for each action, repair notices for
  configuration problems, bus events, and detection of stale sensors and of devices
  that ignore commands.

## Development

Run `uv sync --dev`, then `uv run pytest`, `uv run mypy` and `uv run ruff check .`.
To preview the docs, run `uv run --group docs mkdocs serve`. Conventions, tests and
the release process are in
[Contributing](https://alawresz.github.io/climate_orchestrator/latest/project/contributing/).
[python-semantic-release](https://python-semantic-release.readthedocs.io/) sets the
version from [Conventional Commits](https://www.conventionalcommits.org/).

## Project status

All planned features are in place and have unit and integration tests. The TRV valve
and offset writes are **not yet validated on real devices**, so use the default
`target` calibration mode first. Keep an independent way to heat and cool your home
until the integration has proven itself in your setup.

Issues and PRs are welcome. Attach a debug log and the diagnostics JSON to a bug report
(see
[Troubleshooting](https://alawresz.github.io/climate_orchestrator/latest/reference/troubleshooting/)).

## License

[MIT](./LICENSE)
