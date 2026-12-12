# Tasks

- [x] Inspect upstream Phase 5, local worktrees, tests and existing specifications.
- [x] Run the upstream baseline and record actual results.
- [x] Add failing tests and implement discovery and deterministic input generation.
- [x] Add harness and Docker lifecycle integration and validate the result protocol.
- [x] Integrate datasets, reconciliation across repeated executions, API and SQLite counters.
- [x] Add legacy fixtures, Docker-marked tests, architecture and reproducible examples.
- [x] Run regression and smoke checks and report the available integration results.

Upstream baseline at `737f8ee`: 94 passed, 8 Docker tests skipped.
Phase 6: 115 passed, 12 Docker tests skipped. The available daemon
reported no memory, swap, CPU, or PID controls, so sandbox integration
tests skipped with the preflight reason. Live API smoke checks confirmed
the saved failure dataset, its empty expectations, Python 2 opt-in,
migration compatibility, and separate metrics.
