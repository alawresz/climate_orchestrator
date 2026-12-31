# ADR-0007: Release pushes use a dedicated GitHub App token

**Status:** Accepted
**Date:** 2026-06 (retrospective)

## Context

`main` is protected by a repository **ruleset**: required status checks, no
force-push, no deletion, with a small bypass list. python-semantic-release, run
in CI on merge to `main`, needs to push a release commit (`chore(release): …`)
and a tag back to `main`. The ruleset blocks this unless the actor is on the bypass list.

The two simple solutions do not work:

- **The default `GITHUB_TOKEN`** cannot be granted ruleset bypass; pushes with
  it are rejected (`GH013`).
- **Adding "GitHub Actions" as a bypass actor** is impossible on a *user-owned*
  (non-organization) repo: the API rejects it with
  *"Actor GitHub Actions integration must be part of the ruleset source or owner
  organization"* (422), and the UI offers no way to add it.

A personal repository thus has no built-in actor that can run CI and bypass the ruleset.

## Decision

Use a **dedicated GitHub App** as the release identity. The release workflow
mints a short-lived installation token
(`actions/create-github-app-token`, `permission-contents: write`, from
`secrets.RELEASE_APP_ID` / `RELEASE_APP_PRIVATE_KEY`) and uses it for the PSR
push, the tag, and the start of the docs workflow. The App can be on the bypass list, so its
pushes are accepted, and `main` stays protected against all others.

## Options Considered

| Option                                 | Outcome                                                                                                                 |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `GITHUB_TOKEN` pushes to `main`        | Rejected by the ruleset (`GH013`)                                                                                       |
| Add "GitHub Actions" as a bypass actor | Impossible on a user repo (422)                                                                                         |
| Drop to classic branch protection      | Less protection, and Scorecard cannot read classic protection from the API                                              |
| Personal access token (PAT)            | Works, but needs the account of a person and a secret that is valid for a long time, with more rights than an App token |
| **Dedicated GitHub App (chosen)**      | Can be on the bypass list; short-lived token with few rights; does not depend on a person                               |

## Consequences

- **Easier:** automatic releases work with a protected `main`. The token is short-lived and has
  only `contents: write`.
- **Operational cost:** two repository secrets (`RELEASE_APP_ID`,
  `RELEASE_APP_PRIVATE_KEY`) and an App whose private key must be rotated if
  leaked; the App must remain in the ruleset bypass list.
- **Do not** go back to `GITHUB_TOKEN` or classic protection. The first one blocks the release,
  and the second one decreases the Scorecard result. For the zizmor "github-app token" finding,
  the token is limited to `permission-contents: write`.
