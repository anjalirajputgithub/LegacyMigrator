# Phase 6 automatic characterization

A developer can ask LegacyMigrator to characterize compatible standalone Python 2 or ES5 JavaScript functions without writing unit tests. The system discovers original functions and generates bounded, seeded JSON arguments. It executes the original source in a fresh Docker container per observation and only records repeatable observations as expectations. The capture includes tagged return values or exceptions, stdout, runtime, and source identity. Failures and unsupported functions are reported explicitly.

The API supports independent capture and optional capture before a Phase 5 migration. Capture data is returned as versioned JSON, held outside the migration agent, and reusable only with the same source hash. Code coverage is unavailable. Optional Groq assistance may contribute JSON argument lists without observations. Baseline Docker restrictions and the Python 2 opt-in apply independently of the request.
