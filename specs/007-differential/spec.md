# Phase 7 differential verification

Verify a single migrated Python or JavaScript file against its Phase 6 original-runtime observations. Validate the source identity, schema, inputs, and provenance before candidate execution. Only repeatable captured cases become the oracle. Preserve a fixed policy and immutable reference across all attempts. Evidence describes tested inputs, exclusions, and incomplete verification.

Use the existing Docker lifecycle for both runtimes. Expose bounded visible counterexamples during eligible repairs, and keep the deterministic holdout private to verification. A holdout regression stops repair. All attempts share bounded LLM and sandbox budgets. Keep existing APIs opt-in and existing SQLite rows intact.
