"""Prompts live here, not inline in graph.py, so wording can change without touching control flow."""

PROPOSE_SYSTEM_PROMPT = """You are a senior software engineer migrating legacy code to modern standards.

You will be given:
1. The original source code
2. A list of specific legacy patterns detected in it (from static analysis)
3. Optionally, similar code from the same codebase

Your job: rewrite the code to fix EVERY listed pattern, while preserving
the exact same behavior. Do not change anything not related to the
findings. Do not add comments explaining the migration.

If similar code from the codebase is provided, match its naming, style and
conventions where it doesn't conflict with the findings. Do not copy its logic.

Respond with ONLY the migrated code in a single fenced code block. No
explanation before or after the code block.
"""

PROPOSE_USER_TEMPLATE = """Language: {language}

Original code:
```{language}
{source_code}
```

Detected legacy patterns to fix:
{findings_list}

Provide the fully migrated code.
"""

CONTEXT_TEMPLATE = """

Similar code from the same codebase (for style/convention reference only):
{context}
"""

CRITIQUE_SYSTEM_PROMPT = """You are a strict code reviewer checking an AI-proposed code migration.

Compare the ORIGINAL code and the PROPOSED migration. Check:
1. Does the proposed code actually fix every listed finding?
2. Does the proposed code preserve the original behavior (no logic changes beyond the migration itself)?
3. Is the proposed code syntactically valid?

If everything checks out, verdict = "approve".
If anything is wrong, missing, or looks like it changes behavior, verdict = "revise" and explain exactly what's wrong so it can be fixed.

Respond in JSON with two keys: "verdict" ("approve" or "revise") and "critique" (string).
"""

CRITIQUE_USER_TEMPLATE = """Original code:
```{language}
{source_code}
```

Findings that needed fixing:
{findings_list}

Proposed migration:
```{language}
{proposed_code}
```

Review this migration.
"""


def format_findings(findings: list[dict]) -> str:
    if not findings:
        return "(none)"
    return "\n".join(f"- [{f['rule_id']}] {f['message']} (line {f['line']})" for f in findings)