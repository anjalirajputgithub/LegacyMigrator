"""
One place that knows how to talk to the LLM. If you ever swap providers
or models, this is the only file that changes -- graph.py never
constructs an LLM client directly.
"""

import os
from dotenv import load_dotenv
from langchain_groq import ChatGroq

load_dotenv()

# Configurable via env var so you're not stuck with one hardcoded model.
DEFAULT_MODEL = os.environ.get("MIGRATION_AGENT_MODEL", "llama-3.3-70b-versatile")


def get_llm(temperature: float = 0.0, *, timeout: float = 30):
    """Returns a chat model client. temperature=0 by default -- for code
    migration you want deterministic, consistent output, not creativity.

    Requires GROQ_API_KEY to be set in .env or as an environment variable.
    """
    return ChatGroq(
        model=os.environ.get("MIGRATION_AGENT_MODEL", DEFAULT_MODEL),
        timeout=timeout,
        max_retries=0,
        temperature=temperature,
        api_key=os.environ.get("GROQ_API_KEY"),
    )


def provider_failure(error: Exception) -> str | None:
    """Classify recognizable provider failures without exposing request or response data."""
    from groq import APIConnectionError, APIStatusError, APITimeoutError

    if isinstance(error, APITimeoutError):
        return "Groq request timed out."
    if isinstance(error, APIConnectionError):
        return "Groq could not be reached."
    if isinstance(error, APIStatusError):
        status = error.status_code
        if status in (401, 403):
            return f"Groq rejected the credentials or access (HTTP {status})."
        if status == 429:
            return "Groq rate limit reached (HTTP 429)."
        if status == 404:
            return "Groq could not find the requested resource (HTTP 404)."
        return f"Groq request failed (HTTP {status})."
    return None
