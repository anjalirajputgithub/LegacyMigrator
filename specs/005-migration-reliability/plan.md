# Implementation plan

1. Record the Phase 4 baseline. Write acceptance tests against the existing API and mock external inference and sandbox execution.
2. Add reusable candidate validation and a LangGraph repair edge with a shared attempt budget. Keep approval and verification attached to the selected candidate.
3. Stage each Qdrant replacement under a temporary generation, then publish it through a repository-specific alias using one alias update. Preserve legacy shared-collection reads until a repository receives its first replacement.
4. Extend SQLite additively, exclude unknown historical review and resolution values from new rates, and untrack the generated database.
5. Verify resource controls, bounded output, sanitized errors and prompt separation. Run offline and Docker test suites, then document configuration and API semantics.
