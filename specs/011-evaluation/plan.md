# Implementation plan

1. Record existing regression results and add failing tests for fixture integrity, accounting, resumability, and aggregation.
2. Implement the independent fixtures and common evaluator. Keep experiment switches internal and preserve production verification.
3. Wire the Groq strategies, request ledger, public repository runs, and report generation.
4. Integrate actual reports in analytics. Validate the CLI and browser, document remaining live gates, and provide the CI setup guide.
