"""Validate Groq configuration and structured output without model services."""

import json
from unittest.mock import Mock

import httpx
import pytest

from app.agent import llm
from app.agent.graph import CritiqueResult
from app.characterization.models import InputSuggestions


@pytest.mark.parametrize(("setting", "expected"), [(None, "openai/gpt-oss-120b"), ("configured-groq", "configured-groq")])
def test_groq_uses_the_default_or_configured_model(monkeypatch, setting, expected):
    monkeypatch.delenv("MIGRATION_LLM_PROVIDER", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    if setting is None:
        monkeypatch.delenv("MIGRATION_AGENT_MODEL", raising=False)
    else:
        monkeypatch.setenv("MIGRATION_AGENT_MODEL", setting)
    client = Mock()
    monkeypatch.setattr(llm, "ChatGroq", client)
    assert llm.get_llm(timeout=3) is client.return_value
    assert client.call_args.kwargs["model"] == expected
    assert client.call_args.kwargs["max_retries"] == 0


def test_removed_provider_configuration_does_not_send_code_to_groq(monkeypatch):
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    groq = Mock()
    monkeypatch.setattr(llm, "ChatGroq", groq)
    with pytest.raises(ValueError, match="Groq is the only supported provider"):
        llm.get_llm()
    groq.assert_not_called()


def test_groq_typed_review_and_suggestions(monkeypatch):
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "groq")
    monkeypatch.setenv("MIGRATION_AGENT_MODEL", "test-model")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    replies = iter([{"verdict": "approve", "critique": "Looks good."},
                    {"arguments": [[1, "a"]]}, {"verdict": "invalid", "critique": "Bad."}])
    received = []

    def reply(request):
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "fixture", "object": "chat.completion", "created": 1,
            "model": "test-model", "choices": [{"index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(next(replies))}}]})

    original = llm.ChatGroq
    with httpx.Client(transport=httpx.MockTransport(reply)) as transport:
        monkeypatch.setattr(llm, "ChatGroq", lambda **kwargs: original(http_client=transport, **kwargs))
        model = llm.get_llm()
        reviewer = model.with_structured_output(CritiqueResult, method="json_mode")
        assert reviewer.invoke("Review.").verdict == "approve"
        assert model.with_structured_output(InputSuggestions, method="json_mode").invoke("Suggest.").arguments == [[1, "a"]]
        with pytest.raises(ValueError):
            reviewer.invoke("Review again.")
    assert all(row["response_format"] == {"type": "json_object"} and row["model"] == "test-model" for row in received)
