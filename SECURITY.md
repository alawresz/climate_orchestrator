# Security policy

## Supported versions

Only the **latest release** gets fixes. If you have an older version, update it before you
report a problem.

## Reporting a vulnerability

Do not open a public issue. Use the private form on GitHub:
**[Report a vulnerability](https://github.com/alawresz/climate_orchestrator/security/advisories/new)**.

Include the version of the integration, your Home Assistant version, a description, and the
steps to reproduce the problem if you know them. Do **not** attach the diagnostics file
until you are asked for it, because it can contain the names of your entities and rooms.

One person maintains this project, so reports are handled on a best-effort basis. Fixes go
into a normal release and the changelog.

## Scope

Like every custom component, the integration runs inside Home Assistant without a sandbox.
In scope are problems that let it:

- change something other than the configured climate devices;
- leak data;
- be attacked through crafted entity states.

Report problems in Home Assistant, HACS or device firmware to those projects.

## Verifying release artifacts

Every release zip has build provenance. To check it, run:

```
gh attestation verify climate_orchestrator.zip -R alawresz/climate_orchestrator
```

For an offline check, use the `*.intoto.jsonl` bundle in the release with
`cosign verify-blob --bundle`.
