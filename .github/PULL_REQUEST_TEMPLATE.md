<!--
Thank you for your contribution.

* Commit messages must follow Conventional Commits (https://www.conventionalcommits.org/),
  because they start releases: `feat:` or `fix:` on a `feat/**` or `fix/**` branch makes a
  prerelease, and the merge to main makes the release.
* Change code, tests and docs together.

More information:
https://alawresz.github.io/climate_orchestrator/latest/project/contributing/
-->

## What & why

<!-- What does this change, and what problem does it solve? Link the issue if
there is one (e.g. "Fixes #123"). If behaviour changes, show it before and after. -->

## Checklist

- [ ] Commit/PR title follows Conventional Commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `ci:`, `chore:`)
- [ ] `uv run ruff check . && uv run ruff format --check .` passes
- [ ] `uv run mypy custom_components` passes
- [ ] `uv run pytest` passes, with tests covering the change (≥ 97% coverage gate)
- [ ] Docs updated (relevant chapters under `docs/`; entity changes also in `reference/entities.md`)
- [ ] `strings.json` and `translations/en.json` are byte-identical (if touched)
- [ ] Touched the control math in `control/`? Mention whether you ran mutation tests (`uv run mutmut run`)
