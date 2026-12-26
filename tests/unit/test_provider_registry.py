import json
from types import SimpleNamespace as NS

import pytest

from devpilot.models.budget import cost
from devpilot.models.config import Config
from devpilot.models.retry import backoff, classify
from devpilot.models.smoke import check
from devpilot.runtime.model_provider import FakeModel, configured
from devpilot.runtime.registry import Registry

PAID = {
    "model": "openrouter/test/economy",
    "tier": "economy",
    "api_key_env": "LLM_PAID_TUTOR_KEY",
    "api_base": "https://openrouter.ai/api/v1",
    "input_usd_per_million": "0.35",
    "output_usd_per_million": "1.00",
}


@pytest.fixture
def paid(monkeypatch):
    monkeypatch.setenv(
        "LLM_PAID_MODELS_JSON",
        json.dumps(
            [
                PAID,
                {
                    **PAID,
                    "tier": "premium",
                    "model": "openrouter/test/premium",
                    "input_usd_per_million": "2.50",
                    "output_usd_per_million": "12.00",
                },
            ]
        ),
    )
    monkeypatch.setenv("OPENROUTER_MODEL", PAID["model"])
    monkeypatch.setenv("OPENROUTER_API_KEY", "personal-fixture")
    monkeypatch.setenv("LLM_PAID_TUTOR_KEY", "tutor-fixture")
    return Registry().models


def test_exact_prices_and_credential_isolation(paid, monkeypatch):
    assert paid.groups["fast"].deployments[-2:] == ["tutor_economy", "tutor_premium"]
    economy = paid.deployments["tutor_economy"]
    assert cost(economy, 1000, 500) == 850
    assert cost(paid.deployments["tutor_premium"], 1000, 500) == 8500
    assert economy.credential() == "tutor-fixture"
    assert paid.deployments["openrouter_fallback"].credential() == "personal-fixture"
    monkeypatch.delenv("LLM_PAID_TUTOR_KEY")
    assert not economy.credential()
    assert "fixture" not in paid.model_dump_json()


@pytest.mark.parametrize(
    "invalid",
    [
        {"api_key_env": "OPENROUTER_API_KEY"},
        {"api_key": "forbidden-secret"},
        {"model": "missing-prefix"},
        {"api_base": "https://untrusted.invalid"},
        {"input_usd_per_million": "-1"},
        {"output_usd_per_million": "NaN"},
    ],
)
def test_bad_tutor_record(monkeypatch, invalid):
    monkeypatch.setenv("LLM_PAID_MODELS_JSON", json.dumps([{**PAID, **invalid}]))
    with pytest.raises(ValueError, match="LLM_PAID_MODELS_JSON") as error:
        Registry()
    assert "forbidden-secret" not in str(error.value)


def test_registry_alias_collision(monkeypatch):
    monkeypatch.setenv("LLM_PAID_MODELS_JSON", json.dumps([PAID]))
    with pytest.raises(ValueError, match="Duplicate"):
        Config.load({"deployments": {"tutor_economy": {}}, "groups": {}})


@pytest.mark.parametrize(
    "name,model_env,model,key_env,host",
    [
        ("groq", "GROQ_MODEL", "groq/fixture", "GROQ_API_KEY", "api.groq.com"),
        ("groq_fast", "GROQ_FAST_MODEL", "groq/fast", "GROQ_API_KEY", "api.groq.com"),
        ("xai", "XAI_MODEL", "xai/fixture", "XAI_API_KEY", "api.x.ai"),
        (
            "gemini_primary",
            "GEMINI_PRIMARY_MODEL",
            "gemini/fixture",
            "GEMINI_API_KEY",
            "generativelanguage.googleapis.com",
        ),
        (
            "openrouter_fallback",
            "OPENROUTER_MODEL",
            "openrouter/test/fixture",
            "OPENROUTER_API_KEY",
            "openrouter.ai",
        ),
        (
            "tutor_economy",
            "OPENROUTER_MODEL",
            "openrouter/test/economy",
            "LLM_PAID_TUTOR_KEY",
            "openrouter.ai",
        ),
    ],
)
async def test_smoke_explicit_arguments(
    paid, monkeypatch, name, model_env, model, key_env, host
):
    monkeypatch.setenv(model_env, model)
    monkeypatch.setenv(key_env, "selected-fixture")
    calls = []

    async def call(**kw):
        calls.append(kw)
        return NS(
            usage=NS(prompt_tokens=12, completion_tokens=7),
            choices=[
                NS(message=NS(content='{"kind":"complete"}'), finish_reason="stop")
            ],
        )

    result = await check(Registry().models, name, call=call)
    assert len(calls) == 1 and calls[0]["model"] == model
    assert calls[0]["api_key"] == "selected-fixture"
    assert calls[0]["api_base"].startswith("https://" + host)
    assert calls[0]["num_retries"] == calls[0]["max_retries"] == 0
    assert "fixture" not in str(result)
    if name == "tutor_economy":
        assert result["cost_micros"] == 12


def test_overrides_and_fake(monkeypatch):
    monkeypatch.setenv("LLM_ATTEMPTS_PER_MODEL", "3")
    monkeypatch.setenv("LLM_MAX_TOTAL_ATTEMPTS", "7")
    monkeypatch.setenv("LLM_REQUEST_TOKENS", "500")
    monkeypatch.setenv("LLM_TASK_MICROS", "19")
    registry = Registry()
    p = registry.models.router
    assert (
        p.max_attempts_per_model,
        p.max_total_attempts,
        p.request_tokens,
        p.task_micros,
    ) == (3, 7, 500, 19)
    assert backoff(p.retry, 2, lambda a, b: b / 2) == 2
    assert isinstance(configured(registry), FakeModel)


def test_unsupported_model():
    exc = RuntimeError()
    exc.status_code = 400
    exc.body = {"error": {"code": "model_decommissioned"}}
    assert classify(exc) == "missing"


def test_offline_list_and_missing_tutor(paid, monkeypatch, capsys):
    from devpilot.models.smoke import main

    monkeypatch.delenv("LLM_PAID_TUTOR_KEY")
    monkeypatch.setattr("sys.argv", ["smoke", "--list"])
    assert main() == 0
    output = capsys.readouterr().out
    assert (
        "tutor_economy unavailable" in output
        and "openrouter_fallback configured" in output
    )
    assert "personal-fixture" not in output
    monkeypatch.setattr("sys.argv", ["smoke", "--live", "tutor_economy"])
    assert main() == 1
    assert "unavailable" in capsys.readouterr().out


def test_phase_four_routes(paid):
    registry = Registry()
    expected = {
        "lead": ["groq_fast", "groq", "gemini_secondary", "tutor_economy"],
        "research": ["groq_fast", "gemini_secondary", "tutor_economy"],
        "outreach": ["groq_fast", "gemini_secondary", "groq", "tutor_economy"],
        "conversation": [
            "groq_fast",
            "gemini_secondary",
            "tutor_economy",
            "tutor_premium",
        ],
        "delivery": ["groq_fast", "gemini_secondary", "tutor_economy", "tutor_premium"],
    }
    for role, choices in expected.items():
        assert paid.groups[registry.agents[role].model].deployments == choices + [
            "openrouter_fallback"
        ]
    assert "xai" in paid.deployments


async def test_safe_invalid_output_feedback(paid, caplog, monkeypatch):
    from devpilot.models.exceptions import InvalidOutput

    monkeypatch.setenv("LLM_PAID_TUTOR_KEY", "test-only-key")

    async def call(**kwargs):
        return NS(
            choices=[
                NS(
                    finish_reason="stop",
                    message=NS(
                        content='{"kind":"observe","action":{"kind":"observe","sensitive-key":"private-value","scope":"wrong"}}'
                    ),
                )
            ]
        )

    caplog.set_level("INFO", logger="devpilot.model")
    with pytest.raises(InvalidOutput) as exc:
        await check(paid, "tutor_economy", call=call)
    assert "action.scope" in exc.value.feedback and "literal_error" in caplog.text
    assert "extra_forbidden" in exc.value.feedback
    for value in ("sensitive-key", "private-value", "test-only-key"):
        assert value not in caplog.text + exc.value.feedback
