"""Validate provider selection and local structured output without model services."""

import json
from unittest.mock import Mock

import httpx
import pytest

from app.agent import llm
from app.agent.graph import CritiqueResult
from app.characterization.models import InputSuggestions


def test_groq_is_the_backward_compatible_default(monkeypatch):
    monkeypatch.delenv("MIGRATION_LLM_PROVIDER", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("MIGRATION_AGENT_MODEL", "configured-groq")
    client = Mock()
    monkeypatch.setattr(llm, "ChatGroq", client)
    assert llm.get_llm(timeout=3) is client.return_value
    assert client.call_args.kwargs["model"] == "configured-groq"
    assert client.call_args.kwargs["max_retries"] == 0


def test_unknown_provider_and_nonlocal_ollama_are_rejected(monkeypatch):
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "fallback")
    with pytest.raises(ValueError, match="groq or ollama"):
        llm.get_llm()
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://example.com:11434")
    with pytest.raises(ValueError, match="loopback"):
        llm.get_llm()


def test_ollama_typed_review_and_inputs_without_groq(monkeypatch):
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    cloud = Mock(side_effect=AssertionError("Groq must not be constructed."))
    monkeypatch.setattr(llm, "ChatGroq", cloud)
    replies = iter([{"verdict": "approve", "critique": "Looks good."},
                    {"arguments": [[1, "a"]]}, {"verdict": "invalid", "critique": "Bad."}])
    received = []

    def reply(request):
        assert request.url.host == "127.0.0.1"
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "test-model", "done": True,
            "message": {"role": "assistant", "content": json.dumps(next(replies))}})

    original = llm.ChatOllama
    def local(**kwargs):
        kwargs["client_kwargs"]["transport"] = httpx.MockTransport(reply)
        return original(**kwargs)
    monkeypatch.setattr(llm, "ChatOllama", local)
    model = llm.get_llm()
    reviewer = model.with_structured_output(CritiqueResult, method="json_mode")
    assert reviewer.invoke("Review.").verdict == "approve"
    assert model.with_structured_output(InputSuggestions, method="json_mode").invoke("Suggest.").arguments == [[1, "a"]]
    with pytest.raises(ValueError):
        reviewer.invoke("Review again.")
    assert all(row["format"] == "json" and row["model"] == "test-model" for row in received)
    cloud.assert_not_called()


def test_unavailable_ollama_does_not_switch_to_groq(monkeypatch):
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "test-model")
    cloud = Mock()
    monkeypatch.setattr(llm, "ChatGroq", cloud)
    def unavailable(**kwargs):
        raise httpx.ConnectError("internal address")
    monkeypatch.setattr(llm, "ChatOllama", unavailable, raising=False)
    with pytest.raises(httpx.ConnectError) as error:
        llm.get_llm()
    assert llm.provider_failure(error.value) == "Ollama could not be reached."
    cloud.assert_not_called()
