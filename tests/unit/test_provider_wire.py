"""Exercise the installed LiteLLM transformers, intercepting the actual HTTP send."""

import json

import httpx
import pytest

from devpilot.models.exceptions import InvalidOutput
from devpilot.models.smoke import check, failure
from devpilot.runtime.registry import Registry


@pytest.mark.parametrize(
    "alias,env,model",
    [
        ("gemini_primary", "GEMINI_PRIMARY_MODEL", "gemini/gemini-3.8-flash"),
        ("gemini_secondary", "GEMINI_SECONDARY_MODEL", "gemini/gemini-3.5-flash-lite"),
        ("groq", "GROQ_MODEL", "groq/openai/gpt-oss-120b"),
        ("groq_fast", "GROQ_FAST_MODEL", "groq/openai/gpt-oss-20b"),
        ("xai", "XAI_MODEL", "xai/grok-4.3"),
    ],
)
async def test_provider_wire(monkeypatch, alias, env, model):
    calls = []

    async def send(self, request, **kwargs):
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        answer = '{"kind":"complete","action":null,"summary":"ok"}'
        if alias.startswith("gemini"):
            data = {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": answer}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 20,
                    "candidatesTokenCount": 10,
                    "totalTokenCount": 30,
                },
            }
        else:
            data = {
                "id": "chatcmpl-fixture",
                "model": body["model"],
                "object": "chat.completion",
                "created": 100,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": answer},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "total_tokens": 30,
                },
            }
        return httpx.Response(200, request=request, json=data)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setenv(env, model)
    monkeypatch.setenv(model.split("/")[0].upper() + "_API_KEY", "dummy")
    result = await check(Registry().models, alias)
    assert result["status"] == "ok" and len(calls) == 1
    path, body = calls[0]
    if alias.startswith("gemini"):
        assert path == "/v1beta/models/" + model.split("/")[1] + ":generateContent"
        assert "temperature" not in body["generationConfig"]
        assert body["generationConfig"]["response_mime_type"] == "application/json"
    else:
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == 1024
        if alias.startswith("groq"):
            assert body["reasoning_effort"] == "low"
        else:
            assert "temperature" not in body


def test_safe_probe_errors():
    error = RuntimeError(
        "Sensitive request text with private-key and insufficient credits"
    )
    error.status_code = 400
    assert failure(error) == {
        "status": "failed",
        "reason": "invalid_request",
        "http_status": 400,
        "detail": "billing",
    }
    assert failure(InvalidOutput("output_truncated"))["reason"] == "output_truncated"
