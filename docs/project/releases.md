# Releases

**python-semantic-release** (PSR) calculates the version from the Conventional Commits. The
git tag is the source of truth. PSR writes the version only to
`custom_components/climate_orchestrator/manifest.json`, which Home Assistant and HACS read.

The version in `pyproject.toml` must stay `0.0.0`. `uv.lock` contains that version, so a
change in each release would make `uv lock --check` fail in CI.

```mermaid
flowchart LR
    FB["push to feat/* or fix/*"] --> CI1["CI green"]
    CI1 --> RC["prerelease vX.Y.Z-rc.N<br>(HACS: enable beta versions)"]
    MM["merge to main"] --> CI2["CI green"]
    CI2 --> REL["release workflow<br>(same-repo guard)"]
    REL --> PSR["semantic-release<br>version bump · changelog · tag"]
    PSR --> ZIP["zip + release asset<br>+ provenance attestation"]
    ZIP --> HACS["HACS serves the release"]
```

## Conventional commits drive the version

- `fix:` → patch
- `feat:` → minor
- `feat!:` / `BREAKING CHANGE:` → major
- Other types (for example `chore:` or `docs:`) do not start a release.

## Branch-based prereleases

PSR releases from the branch on which it runs (`[tool.semantic_release.branches]`):

- **A push to a `feat/*` or `fix/*` branch** makes an `X.Y.Z-rc.N` **prerelease** when CI is
  green. To install it, testers turn on *Show beta versions* in HACS.
- **A merge into `main`** makes the stable `X.Y.Z` release.

For a prerelease, PSR also commits the version and the tag to the feature branch. The
`[skip ci]` in the commit message prevents a loop.

## The release workflow

**`release.yml`** makes both types of release. It starts after a *successful* CI run for a
**push** to `main`, `feat/**` or `fix/**` (`workflow_run`). A CI run for a pull request does
not start it, because the jobs in that run can be skipped. PSR then does these steps:

1. It reads the branch configuration to select a stable release or a prerelease.
2. It writes the version to `manifest.json`.
3. It adds the new entries to `CHANGELOG.md`.
4. It runs `build_command`, which makes `dist/climate_orchestrator.zip` with the manifest at
   the root.
5. It commits (`chore(release): … [skip ci]`) and tags.
6. It publishes the GitHub Release with the zip (`[tool.semantic_release.publish]`).

The workflow then downloads the zip again. The release fails if `manifest.json` is not at the
root or if its `version` is not the same as the tag.

## Provenance and HACS consumption

- `actions/attest-build-provenance` records how the zip was built. To check it, run
  `gh attestation verify climate_orchestrator.zip -R <repo>`. The Sigstore bundle
  `climate_orchestrator.zip.intoto.jsonl` is also in the release, for the OpenSSF Scorecard
  and for offline checks (`cosign verify-blob --bundle`).
- HACS installs the same zip, because `hacs.json` sets `zip_release` and `filename`.

For the security of the release job, see [Tooling](tooling.md#supply-chain-notes).

Next: [Contributing](contributing.md)
