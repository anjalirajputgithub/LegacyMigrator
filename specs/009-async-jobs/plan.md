# Implementation plan

1. Measure the existing offline baseline.
2. Test durable job state and idempotency against a new local SQLite store. Use Redis only to deliver RQ job identifiers.
3. Reuse Phase 8 execution with process-local progress and cancellation hooks. Add worker supervision, interrupted-job handling and bounded storage.
4. Validate the offline job contract and run a real Redis/RQ worker in a separate process.
5. Verify Groq configuration and structured results. Run the complete regression suite and document host-specific validations.
