"""Validate and construct the configured model provider without fallback."""

from dataclasses import dataclass
import os
import re
from urllib.parse import urlsplit

from dotenv import load_dotenv
from groq import APIConnectionError, APIStatusError, APITimeoutError
import httpx
from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama
from ollama import ResponseError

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
    if name not in {"groq", "ollama"}:
        raise ProviderConfigurationError("MIGRATION_LLM_PROVIDER must be groq or ollama.")
    model = (os.getenv("MIGRATION_AGENT_MODEL", "llama-3.3-70b-versatile") if name == "groq"
             else os.getenv("OLLAMA_MODEL", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", model):
        key = "MIGRATION_AGENT_MODEL" if name == "groq" else "OLLAMA_MODEL"
        raise ProviderConfigurationError(f"Set {key} to a valid model name.")
    if name == "groq":
        return Provider(name, model)
    try:
        address = urlsplit(os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip())
        if (address.scheme == "http" and address.hostname in {"127.0.0.1", "::1", "localhost"}
                and address.port and not address.username and not address.password
                and address.path in {"", "/"} and not address.query and not address.fragment):
            return Provider(name, model, address.geturl().rstrip("/"))
    except ValueError:
        pass
    raise ProviderConfigurationError("OLLAMA_BASE_URL must be an HTTP loopback address with an explicit port.")


def get_llm(temperature: float = 0.0, *, timeout: float = 30):
    provider = provider_settings()
    if provider.name == "ollama":
        return ChatOllama(model=provider.model, base_url=provider.base_url, temperature=temperature,
                          client_kwargs={"timeout": timeout, "trust_env": False, "follow_redirects": False})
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
            return "Groq could not find the requested resource (HTTP 404)."
        return f"Groq request failed (HTTP {status})."
    if isinstance(error, httpx.TimeoutException):
        return "Ollama request timed out."
    if isinstance(error, (ConnectionError, httpx.NetworkError)):
        return "Ollama could not be reached."
    if isinstance(error, ResponseError):
        if error.status_code == 404:
            return "Ollama could not find the configured model. Pull it on the local Ollama server."
        return f"Ollama request failed (HTTP {error.status_code})."
    return None
