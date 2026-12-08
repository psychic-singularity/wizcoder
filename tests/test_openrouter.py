import json

import httpx
import pytest

from agent import OPENROUTER_DEFAULT_MODEL, CodeGenerationOutput, get_llm
from repo_agent import Action


def configure(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_BASE", raising=False)


def test_openrouter_requires_api_key(monkeypatch):
    configure(monkeypatch)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ValueError, match="Missing OPENROUTER_API_KEY"):
        get_llm()


def test_openrouter_explicit_model_override(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    assert get_llm().model_name == "openrouter/free"


@pytest.mark.parametrize("stream", [False, True])
def test_openrouter_structured_modes(monkeypatch, stream):
    configure(monkeypatch)
    schema = CodeGenerationOutput if stream else Action
    expected = (
        CodeGenerationOutput(reasoning="fixture", code="answer = 42", test_code="def test_answer(): assert True")
        if stream else Action(action="reply", text="fixture")
    )

    def send(_, request, **kwargs):
        payload = json.loads(request.read())
        assert request.url.host == "openrouter.ai"
        assert payload["model"] == OPENROUTER_DEFAULT_MODEL
        assert payload["provider"]["require_parameters"] is True
        assert payload["tool_choice"]["function"]["name"] == schema.__name__
        assert payload["stream"] is stream
        call = {
            "id": "call_fixture",
            "type": "function",
            "function": {"name": schema.__name__, "arguments": expected.model_dump_json()},
        }
        if stream:
            call["index"] = 0
        response = {
            "id": "gen-fixture",
            "model": OPENROUTER_DEFAULT_MODEL,
            "created": 1,
            "system_fingerprint": None,
            "object": "chat.completion.chunk" if stream else "chat.completion",
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                ("delta" if stream else "message"): {
                    "role": "assistant", "content": None, "tool_calls": [call],
                },
            }],
        }
        if stream:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                text=f"data: {json.dumps(response)}\n\ndata: [DONE]\n\n", request=request,
            )
        return httpx.Response(200, json=response, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    model = get_llm(repo_mode=not stream)
    assert model.profile["max_input_tokens"] == 1_048_576
    structured = model.with_structured_output(schema)
    parsed = list(structured.stream("fixture"))[-1] if stream else structured.invoke("fixture")
    assert parsed == expected
