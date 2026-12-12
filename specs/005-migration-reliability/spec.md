# Phase 5 migration reliability

A developer running LegacyMigrator locally can inspect what a single-file migration resolved, identify failed verification, and review the best available candidate when automatic repair stops.

- Preserve the existing routes, Python and JavaScript rules, and offline test configuration. Add migration, review, syntax, and attempt details to the existing response.
- Track unresolved findings by rule and matched tokens, independent of location. Report new occurrences separately. A candidate with invalid syntax earns no resolution credit.
- Use one configurable candidate budget across proposal and repairs. Validate syntax and rules, review behavior, and run the original supplied tests. Retry candidate failures. Stop on provider or sandbox infrastructure errors.
- Persist a successful repository index until its complete replacement is ready. Empty indexes work with any configured embedding dimension. Limit the context sent to the model.
- Preserve the SQLite metrics history and report measurable outcomes. Keep reviewer verdicts and test results independent.
- Keep the sandbox isolated. Bound input, output, provider latency and container runtime. Treat source, retrieved examples and diagnostic output as untrusted prompt data.

Completion requires offline regressions, separately identifiable Docker integration results, and operator documentation. This phase covers single-file migrations and the existing HTTP API.
