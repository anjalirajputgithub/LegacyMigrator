# Implementation plan

1. Verify Phase 5 and identify syntax, validation, and sandbox reuse points.
2. Design bounded AST discovery and seeded input generation. Start with dependency-free standalone functions plus explicit supported standard-library calls.
3. Route trusted harnesses through the existing Docker lifecycle. Serialize a tagged observation, including captured stdout. Reject invalid protocol data and incomplete observations.
4. Assemble a hashed, versioned dataset. Keep runtime failures and repeated-run inconsistencies out of expected outcomes. Integrate the API and SQLite metrics.
5. Run offline and real-runtime tests where the host enforces the required Docker controls. Document runtime setup, limitations, and a reproducible demonstration.
