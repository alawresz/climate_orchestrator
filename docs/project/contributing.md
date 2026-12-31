# Contributing

The code is in `custom_components/climate_orchestrator/` and the tests are in `tests/`. To
try your changes in Home Assistant, use the
[manual installation](../getting-started/installation.md#manual).

## Dev environment setup

The project uses [uv](https://github.com/astral-sh/uv), [ruff](https://docs.astral.sh/ruff/),
[mypy](https://mypy-lang.org/), and [pytest](https://pytest.org/) with
[`pytest-homeassistant-custom-component`](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component).

```bash
uv venv --python 3.14 && uv sync --dev   # create env, install deps
uv run ruff check . && uv run ruff format --check .
uv run mypy custom_components/climate_orchestrator
uv run pytest                            # fast: tests only
uv run pytest --cov=custom_components/climate_orchestrator   # with coverage (CI gate: 97%)
uv run mutmut run                        # mutation-test the control/ math
```

For the tests, see [Testing](testing.md). For the CI checks, see [Tooling](tooling.md).

### Local docs preview

The documentation uses MkDocs Material:

```bash
uv run --group docs mkdocs serve
```

## Project conventions

- **Code, tests and docs change together.** If users can see the change, update the user
  docs, usually the [reference](../reference/entities.md) or
  [How it controls](../guides/how-it-controls.md). If the design changes, update the
  internals. Test logic with unit tests, and Home Assistant code with
  `pytest-homeassistant-custom-component`.
- **Keep `strings.json` and `translations/en.json` identical.** Edit one and copy it over the
  other. CI and pre-commit fail if they are different.
- **Your commit message starts a release.** `fix:` gives a patch version, `feat:` a minor
  version, and `feat!:` or `BREAKING CHANGE:` a major version. The text goes into the
  changelog. See [Releases](releases.md).
- **Update `quality_scale.yaml`.**
  `custom_components/climate_orchestrator/quality_scale.yaml` tracks the quality scale of
  Home Assistant. If your change affects one of its rules, update the entry and its `comment`
  in the same PR.

For the coding style, see [Tooling](tooling.md#ruff-ruleset-rationale).

Next: [Architecture](../internals/architecture.md)
