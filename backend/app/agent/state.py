"""
The graph's shared state. Every node reads from this and returns updates
to it -- LangGraph merges those updates back in automatically.
"""

from typing import TypedDict, Literal


class MigrationState(TypedDict):
    # Set once at the start, never changed by nodes:
    source_code: str
    language: str
    findings: list[dict]          # from Phase 1's analyzer -- the "what's wrong" list
    repo_id: str                  # Phase 3: which indexed codebase to pull context from ("" = none)

    # Filled in as the graph runs:
    context: str                  # Phase 3: similar code retrieved from the codebase
    proposed_code: str
    critique: str
    verdict: Literal["approve", "revise", ""]
    revision_count: int           # safety limit so it can't loop forever
    final_code: str
    explanation: str