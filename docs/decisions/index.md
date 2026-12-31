# Architecture decisions

[Architecture Decision Records](https://adr.github.io/) (ADRs) explain why the design is as it
is. Each one has the context, the options, the decision and its consequences.

## Conventions

- **The number shows when the ADR was written**, not when the decision was made. The
  **Date** field shows the date of the decision.
- **Accepted ADRs stay.** If a later decision replaces one, write a new ADR and mark the old
  one as *Superseded by ADR-NNNN*.
- **Status** is one of *Proposed*, *Accepted*, *Superseded*, or *Deprecated*.

## Records

Records 0002 to 0007 were written after the decision.

| ADR                                         | Title                                               | Status   | Decided |
| ------------------------------------------- | --------------------------------------------------- | -------- | ------- |
| [0001](0001-device-profiles.md)             | Device profiles for hardware quirks                 | Accepted | 2026-06 |
| [0002](0002-pure-control-core.md)           | A pure, Home Assistant-free control core            | Accepted | 2026-06 |
| [0003](0003-area-sensor-resolution.md)      | Resolve room sensors from the area registry         | Accepted | 2026-06 |
| [0004](0004-trv-calibration-mpc.md)         | TRV calibration strategies + MPC valve control      | Accepted | 2026-06 |
| [0005](0005-store-schema-versioning.md)     | Store schema versioning with downgrade-safe discard | Accepted | 2026-06 |
| [0006](0006-version-and-packaging-gates.md) | Version and packaging gates                         | Accepted | 2026-06 |
| [0007](0007-github-app-release.md)          | Release pushes use a dedicated GitHub App token     | Accepted | 2026-06 |
| [0011](0011-per-area-climate-entities.md)   | Offset-backed per-area climate entities             | Accepted | 2026-12 |
