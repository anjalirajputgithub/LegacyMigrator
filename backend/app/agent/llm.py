"""Validate and construct the configured model provider without fallback."""

from dataclasses import dataclass
import os
import re

from dotenv import load_dotenv
from groq import APIConnectionError, APIStatusError, APITimeoutError
from langchain_groq import ChatGroq

load_dotenv()


class ProviderConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    base_url: str = ""


def provider_settings():
    name = os.getenv("MIGRATION_LLM_PROVIDER", "groq").strip().lower()
    if name != "groq":
        raise ProviderConfigurationError("Groq is the only supported provider. Remove MIGRATION_LLM_PROVIDER or set it to groq.")
    model = os.getenv("MIGRATION_AGENT_MODEL", "openai/gpt-oss-120b").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", model):
        raise ProviderConfigurationError("Set MIGRATION_AGENT_MODEL to a valid Groq model name.")
    # Keep the stored provider shape compatible with previously queued Groq jobs.
    return Provider(name, model)


def get_llm(temperature: float = 0.0, *, timeout: float = 30):
    provider = provider_settings()
    key = os.getenv("GROQ_API_KEY")
    if not key or not key.strip():
        raise ProviderConfigurationError("GROQ_API_KEY is missing for the selected Groq provider.")
    return ChatGroq(model=provider.model, timeout=timeout, max_retries=0, temperature=temperature, api_key=key)


def provider_failure(error: Exception) -> str | None:
    """Classify failures without exposing credentials, URLs, or payloads."""
    if isinstance(error, ProviderConfigurationError):
        return str(error)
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
            return "Groq returned HTTP 404. Check MIGRATION_AGENT_MODEL and any GROQ_API_BASE override."
        return f"Groq request failed (HTTP {status})."
    return None
