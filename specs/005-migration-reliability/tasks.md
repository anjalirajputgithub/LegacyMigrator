# Tasks

- [x] Inspect the Phase 4 checkout and existing tests.
- [x] Record baseline results and reproduce failures with regression tests.
- [x] Implement deterministic syntax and finding comparison.
- [x] Implement bounded LangGraph repair and explicit outcome tracking.
- [x] Implement recoverable RAG index replacement and bounded context.
- [x] Extend SQLite metrics and untrack the database.
- [x] Harden sandbox execution and HTTP input handling.
- [x] Verify behavior and update README, state diagram and environment template.

The Phase 4 baseline on this host was 68 passing tests and one failure in
the memory-limit integration test. Docker reports no cgroup resource
controls. Phase 5 refuses sandbox execution on such a daemon. The configured
Docker integration tests remain pending verification on a supported Docker
host. The offline suite and live local Qdrant smoke test passed.
