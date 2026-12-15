# Phase 9 repository jobs and model providers

A local user submits a validated Phase 8 repository migration, follows durable job events, cancels queued or running work, and retrieves the job's own report and artifacts. Queue execution state, migration decision, and verification outcome have separate fields. The synchronous APIs continue to work.

A user can select Groq or local Ollama through environment settings. Generation and typed review share the chosen provider. Invalid configuration and unavailable providers fail explicitly.
