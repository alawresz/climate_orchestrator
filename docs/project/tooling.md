# Tooling and CI

This page lists the development tools, the two Python version settings, and the CI
workflows.

## Stack at a glance

| Concern       | Choice                                                 | Notes                                              |
| ------------- | ------------------------------------------------------ | -------------------------------------------------- |
| Env/deps      | **uv**                                                 | Lockfile, and `uv run` for tasks.                  |
| Lint + format | **ruff**                                               | Lint and format.                                   |
| Types         | **mypy**                                               | See [below](#mypy-strict-config).                  |
| Tests         | **pytest** + **pytest-homeassistant-custom-component** | The `hass` fixture and helpers for config entries. |
| Snapshots     | **syrupy**                                             | Entity-state and diagnostics snapshot tests.       |
| Coverage      | **pytest-cov**                                         | CI fails below 97% (line and branch).              |
| Hooks         | **pre-commit**                                         | See [below](#pre-commit).                          |
| CI            | **GitHub Actions**                                     | See below.                                         |
| HA validation | **hassfest** + **HACS action**                         | Checks of the manifest and the HACS package.       |

## uv and the lockfile

The lockfile `uv.lock` is in Git, so every developer and every CI run uses the same
versions. `uv sync --dev` installs them, and `uv run <task>` runs a command with them.

## Python versions: two gates

Users do not install the integration as a Python package. HACS copies the folder
`custom_components/climate_orchestrator/`, and Home Assistant reads only `manifest.json` to
install `scipy`. `pyproject.toml` is thus only for development, and there are two version
settings:

- **`requires-python` (now `>=3.14.2`)** is the Python version for development and tests. It
  follows Home Assistant, so that uv does not also resolve old Home Assistant versions. The
  `python_version` of mypy is the same, because mypy reads the installed `homeassistant`
  source.
- **`target-version` of ruff (now `py314`)** is the oldest Python version on which the code
  must run. Nothing checks the version when a user installs the integration, so ruff is the
  only check.

Every module has `from __future__ import annotations`. This was necessary for Python versions
before 3.14, because type-only imports are in `if TYPE_CHECKING:` blocks. The minimum Home
Assistant version now has Python 3.14, so a separate change can remove these lines and the
`FA` rules of ruff.

## ruff ruleset rationale

ruff checks and formats the code. For the rules, see `pyproject.toml`. The coding style is:

- **Type hints** on all functions. Do not use `Any` without a reason.
- **Frozen dataclasses** (`frozen=True, slots=True`) for values. Only the coordinator has
  state that changes.
- **`StrEnum` or a constant in `const.py`** instead of a string in the code.
- **Pure functions** for control logic. I/O is only in the coordinator and the adapter.
- **No blocking calls** in the event loop. Use the `async_*` functions of Home Assistant.
- **Specific exceptions**, no bare `except`, and `%` formatting in log messages.
- **Docstrings** for modules and public functions.

## mypy strict config

mypy checks the integration with `disallow_untyped_defs` and `warn_return_any`:

```bash
uv run mypy custom_components/climate_orchestrator
```

## pre-commit

The hooks run ruff, mypy, codespell, checks of JSON, YAML and whitespace, and the comparison
of `strings.json` with `translations/en.json` (see
[Contributing](contributing.md#project-conventions)).

## CI workflows (GitHub Actions)

### `ci.yml`

The `changes` job looks at which files changed, so a change of only the docs does not run all
tests. A pull request is compared with its base branch. A push is compared with the **last
release tag**, because the next release contains all commits since then. Otherwise, a push with
only docs could start a release with code that was not tested.

A pull request from a `feat/**` or `fix/**` branch of this repository does not run CI again,
because the push already did. A new push stops the old run. The jobs are:

- **lint** (all changes): `uv lock --check`, ruff, codespell, the comparison of `strings.json`
  with `translations/en.json`, and two checks of the workflows: **zizmor** for security and
  **actionlint** for errors.
- **test** (code): mypy and pytest. The coverage and the test results go to Codecov, also if a
  test fails. In CI only, a test has a limit of 120 s, and Hypothesis has no deadline.
- **docs** (docs): the strict MkDocs build. A broken internal link fails the job.
- **hassfest** (integration): checks the manifest and `strings.json`.
- **hacs** (integration): `hacs/action` with `category: integration`.
  It runs with no `ignore`, because the Marketplace catalog (`hacs/default`)
  rejects repositories that skip a check. The brands check passes on
  `custom_components/climate_orchestrator/brand/icon.png`. The SVG source stays
  in the repo-root `brand/`.

### Scheduled workflows

These run each week. If one fails, it opens an issue with the `ci` label and closes it after
the next successful run.

- **`links.yml`** checks the external links in the docs, the README and the templates.
- **`ha-dev.yml`** runs the tests with the newest *pre-release* of Home Assistant (also mypy)
  and with the **oldest supported version** (now 2026.3). If the second one fails, fix the code
  or increase the minimum version.

### Other workflows

- **`scorecard.yml`** runs the OpenSSF Scorecard each week.
- **`codeql.yml`** runs CodeQL on the Python code and the workflows, each week and on each push
  to `main`.
- **`dependabot-automerge.yml`** merges minor and patch updates from Dependabot when CI is
  green. You must merge major updates by hand.
- **`docs.yml`** publishes the docs with mike to GitHub Pages. `release.yml` starts it for a
  stable release, which updates **X.Y** and **latest**. It does not use the `release` event,
  because prereleases also send that event and must not change the docs. After a change of only
  the docs, start it by hand (`workflow_dispatch`) for the current version.

## Changing the config entry

If you rename a config key or change its type, do these steps. A new optional key with a
default does not need them.

1. Increase `CONFIG_ENTRY_VERSION` in `const.py`. The config flow uses it too.
2. Add the conversion to `__init__.async_migrate_entry`.
3. Add a test with a `MockConfigEntry` that has the old version and data.

## Supply-chain notes

- Third-party actions are **pinned by commit SHA**, and Dependabot updates them. The exceptions
  are `hassfest@master` and `hacs@main`, which cannot be pinned.
- **zizmor** checks the workflows. Each accepted finding has a comment with the reason.
- The release job runs only if `head_repository == github.repository`.
- Each release has a build provenance (see [Releases](releases.md)).

Next: [Releases](releases.md)
