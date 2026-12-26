import asyncio
from types import SimpleNamespace as NS

import httpx
import pytest
from sqlalchemy import select

from devpilot.domain.tasks import Task
from devpilot.models.budget import summary
from devpilot.models.config import Config
from devpilot.models.contracts import ModelRequest
from devpilot.models.exceptions import (
    BudgetExceeded,
    ContextExceeded,
    Refusal,
    Retryable,
    RoutingError,
)
from devpilot.models.router import Router
from devpilot.persistence.models import audit, tasks
from devpilot.persistence.repositories import get
from devpilot.runtime.tasks import enqueue_task


class Clock:
    def __init__(self):
        self.time = 0
        self.delays = []

    async def sleep(self, value):
        self.time += value
        self.delays.append(value)


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        value = self.steps.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            r = httpx.Response(
                value,
                request=httpx.Request("POST", "https://fixture.invalid"),
                headers={"Retry-After": "91"} if value == 429 else {},
            )
            r.raise_for_status()
        return NS(
            usage=NS(prompt_tokens=12, completion_tokens=7),
            choices=[
                NS(
                    message=NS(content=value, refusal=value == "refuse"),
                    finish_reason="stop",
                )
            ],
        )


ok = '{"kind":"complete","summary":"done"}'


@pytest.fixture
async def setup(db, operator, monkeypatch):
    for k in ("GOOGLE_TEST", "OTHER_TEST"):
        monkeypatch.setenv(k, k + "-secret")

    async def make(*steps, count=3, **policy):
        t = Task(run_id="run", agent="lead", objective="review")
        async with db.begin() as c:
            await enqueue_task(c, t)
        r = ModelRequest(
            request_id=t.id,
            run_id=t.run_id,
            task_id=t.id,
            agent_id=t.agent,
            model_group="group",
            messages=[
                {"role": "system", "content": "instructions"},
                {"role": "user", "content": "untrusted"},
            ],
            step=0,
        )
        deployments = {
            name: {
                "model": model,
                "api_key_env": "OTHER_TEST" if name == "new" else "GOOGLE_TEST",
                "input_usd_per_million": 1,
                "output_usd_per_million": 2,
            }
            for name, model in list(
                zip(
                    ["primary", "secondary", "new"],
                    ["gemini/a", "gemini/b", "openrouter/example/c"],
                )
            )[:count]
        }
        config = Config.model_validate(
            {
                "router": {"retry": {"jitter": False}, **policy},
                "groups": {"group": {"deployments": list(deployments)}},
                "deployments": deployments,
            }
        )
        clock = Clock()
        script = Script(*steps)
        return (
            Router(config, call=script, clock=lambda: clock.time, sleep=clock.sleep),
            r,
            script,
            clock,
        )

    return make


@pytest.mark.parametrize(
    "steps,expected",
    [
        ([ok], "primary"),
        ([429, ok], "secondary"),
        ([401, ok], "new"),
        ([403, ok], "secondary"),
        ([404, ok], "secondary"),
        ([429, 429, ok], "new"),
        (["bad", "bad", ok], "secondary"),
    ],
)
async def test_priority(db, setup, steps, expected):
    router, r, script, _clock = await setup(*steps)
    result = await router.route(db, r)
    assert result.deployment_id == expected and result.attempts == len(steps)
    assert all(
        k["num_retries"] == k["max_retries"] == 0 and "tools" not in k
        for k in script.calls
    )
    if steps[0] == 429:
        assert router.health.states["primary"].until == 91
    if steps[0] == "bad":
        assert len(script.calls[1]["messages"]) == 3
    if steps[0] == 401:
        assert router.health.states["secondary"].disabled == "auth"
    assert (await Router(router.config, call=Script()).route(db, r)) == result
    async with db.connect() as c:
        report = await summary(c, "run")
        assert report["agent_micros"]["lead"] >= 26
        assert report["tokens"] >= 19
        assert "secret" not in str((await c.scalars(select(audit.c.body))).all())


@pytest.mark.parametrize("error", [TimeoutError(), 503, httpx.ConnectError("offline")])
async def test_backoff(db, setup, error):
    router, r, _script, clock = await setup(
        error, error, ok, count=1, max_attempts_per_model=3
    )
    assert (await router.route(db, r)).attempts == 3
    assert clock.delays == [1, 2]
    async with db.connect() as c:
        assert (await get(c, tasks, r.task_id)).tokens == (await summary(c, "run"))[
            "tokens"
        ]


@pytest.mark.parametrize(
    "value,error",
    [("refuse", Refusal), (400, RoutingError), (429, Retryable), (401, RoutingError)],
)
async def test_stop(db, setup, value, error):
    router, r, script, _ = await setup(value, ok, count=1 if value in (401, 429) else 3)
    with pytest.raises(error):
        await router.route(db, r)
    assert len(script.calls) == 1


async def test_deadline_and_attempt_limit(db, setup):
    router, r, script, clock = await setup(503, ok, count=1, total_timeout_seconds=1)
    with pytest.raises(Retryable, match="deadline"):
        await router.route(db, r)
    assert clock.delays == []
    router, r, script, _ = await setup(429, ok, max_total_attempts=1)
    with pytest.raises(Retryable):
        await router.route(db, r)
    assert len(script.calls) == 1


async def test_eligibility(db, setup, monkeypatch):
    router, r, script, _ = await setup(ok)
    monkeypatch.delenv("GOOGLE_TEST")
    monkeypatch.delenv("OTHER_TEST")
    with pytest.raises(RoutingError, match="no_eligible"):
        await router.route(db, r)
    assert not script.calls


async def test_context_and_json(db, setup):
    router, r, script, _ = await setup(ok)
    for name, d in list(router.config.deployments.items()):
        router.config.deployments[name] = d.model_copy(update={"context_tokens": 1})
    with pytest.raises(ContextExceeded):
        await router.route(db, r)
    router.config.deployments["new"] = d.model_copy(update={"structured_output": False})
    await router.route(db, r)
    assert script.calls[0]["response_format"] == {"type": "json_object"}


async def test_budgets(db, setup):
    for policy in (
        {"request_tokens": 1},
        {"session_micros": 2},
        {"agent_daily_micros": {"lead": 1}},
    ):
        router, r, script, _ = await setup(ok, **policy)
        with pytest.raises(BudgetExceeded):
            await router.route(db, r)
        assert not script.calls


async def test_concurrent_reservations(db, setup):
    from devpilot.models.budget import reserve

    router, r, _, _ = await setup(ok, session_micros=50)
    _, other, _, _ = await setup(ok)

    async def take(req):
        return await reserve(
            db,
            req,
            router.policy,
            "new",
            router.config.deployments["new"],
            20,
            10,
            1,
            None,
        )

    results = await asyncio.gather(take(r), take(other), return_exceptions=True)
    assert sum(isinstance(x, BudgetExceeded) for x in results) == 1


async def test_probe(db, setup):
    router, r, _script, _clock = await setup(429, count=1)
    with pytest.raises(Retryable):
        await router.route(db, r)
    assert not await router.health.acquire("primary", 90)
    assert (
        sum(
            await asyncio.gather(
                *(router.health.acquire("primary", 92) for _ in range(3))
            )
        )
        == 1
    )


async def test_unknown_cost(db, setup):
    for cap in (None, 100000):
        router, r, script, _ = await setup(ok, session_micros=cap, count=1)
        router.config.deployments["primary"] = router.config.deployments[
            "primary"
        ].model_copy(update={"output_usd_per_million": None})
        if cap is None:
            assert (await router.route(db, r)).cost_usd is None
        else:
            with pytest.raises(BudgetExceeded, match="unpriced"):
                await router.route(db, r)
            assert not script.calls


async def test_litellm_mock_only():
    from devpilot.domain.actions import Decision
    from devpilot.models.provider import completion
    from devpilot.runtime.registry import Registry

    deployments = Registry().models.deployments
    for name, model in (
        ("gemini_primary", "gemini/fixture"),
        ("openrouter_fallback", "openrouter/example/fixture"),
        ("groq", "groq/fixture"),
        ("xai", "xai/fixture"),
    ):
        response = await completion(
            model=model,
            api_key="fixture",
            api_base=deployments[name].api_base,
            mock_response=ok,
            messages=[
                {"role": "system", "content": "Return JSON"},
                {"role": "user", "content": "test"},
            ],
            temperature=0.2,
            max_tokens=100,
            timeout=1,
            num_retries=0,
            max_retries=0,
            response_format=Decision
            if deployments[name].structured_output
            else {"type": "json_object"},
        )
        assert (
            Decision.model_validate_json(response.choices[0].message.content).kind
            == "complete"
        )


async def test_attempts_survive_restart(db, setup):
    router, r, _, _ = await setup(429, max_total_attempts=1)
    with pytest.raises(Retryable):
        await router.route(db, r)
    script = Script(ok)
    with pytest.raises(RoutingError, match="attempt_limit"):
        await Router(router.config, call=script).route(db, r)
    assert not script.calls


async def test_transient_immediate_fallback(db, setup):
    router, r, _script, clock = await setup(TimeoutError(), ok)
    assert (await router.route(db, r)).deployment_id == "secondary"
    assert clock.delays == []


async def test_permanent_quota(db, setup):
    error = RuntimeError()
    error.status_code = 429
    error.body = {"error": {"code": "insufficient_quota"}}
    router, r, _script, _ = await setup(error, ok)
    assert (await router.route(db, r)).deployment_id == "new"
    assert router.health.states["secondary"].disabled == "quota"


async def test_personal_failure_tutor_fallback(db, setup, registry, monkeypatch):
    import json

    from devpilot.runtime.model_provider import configured
    from devpilot.runtime.registry import Registry

    tutor = {
        "model": "openrouter/test/fixture",
        "api_base": "https://openrouter.ai/api/v1",
        "tier": "economy",
        "api_key_env": "LLM_PAID_TUTOR_KEY",
        "input_usd_per_million": "0.35",
        "output_usd_per_million": "1.00",
    }
    monkeypatch.setenv("LLM_PAID_MODELS_JSON", json.dumps([tutor]))
    monkeypatch.setenv("OPENROUTER_MODEL", tutor["model"])
    monkeypatch.setenv("OPENROUTER_API_KEY", "personal-fixture")
    monkeypatch.setenv("LLM_PAID_TUTOR_KEY", "tutor-fixture")
    monkeypatch.setenv("GROQ_MODEL", "groq/fixture")
    monkeypatch.setenv("GROQ_API_KEY", "groq-fixture")
    monkeypatch.setenv("MODEL_MODE", "real")
    path = registry.root / "config/agents/lead.yaml"
    path.write_text(
        path.read_text() + "\nmodel_preferences: [openrouter_fallback, tutor_economy]\n"
    )
    router = configured(Registry(registry.root))
    _, req, script, _ = await setup(401, ok)
    router.call = script
    result = await router.route(db, req.model_copy(update={"model_group": "reasoning"}))
    assert [kw["api_key"] for kw in script.calls] == [
        "personal-fixture",
        "tutor-fixture",
    ]
    assert result.deployment_id == "tutor_economy"
    async with db.connect() as c:
        rows = (
            await c.scalars(
                select(audit.c.body)
                .where(audit.c.kind == "model")
                .order_by(audit.c.created_at)
            )
        ).all()
        assert rows[1]["fallback_reason"] == "auth" and rows[1]["tier"] == "economy"
        assert rows[1]["cost_micros"] == 12 and rows[1]["latency_ms"] >= 0
        usage = await summary(c, "run")
        assert usage["payer_micros"] == {"personal": None, "tutor": 12}
        assert all(usage["payer_tokens"][k] > 0 for k in ("personal", "tutor"))
        totals = usage["deployment_micros"]
        assert totals == {"openrouter_fallback": None, "tutor_economy": 12}
        assert "personal-fixture" not in str(rows) and "tutor-fixture" not in str(rows)


@pytest.mark.parametrize("limit", ["request_micros", "task_micros"])
async def test_cost_caps(db, setup, limit):
    router, req, script, _ = await setup(ok, **{limit: 1})
    with pytest.raises(BudgetExceeded):
        await router.route(db, req)
    assert script.calls == []


async def test_virtual_deadline_before_fallback(db, setup):
    from datetime import timedelta

    from devpilot.persistence.models import sessions

    router, r, script, _ = await setup(503, ok)
    async with db.begin() as c:
        run = await get(c, sessions, r.run_id)
        task = await get(c, tasks, r.task_id)
        await c.execute(
            tasks.update()
            .where(tasks.c.id == task.id)
            .values(body=task.body | {"deadline": run.virtual_now.isoformat()})
        )

    async def advance(**kwargs):
        async with db.begin() as c:
            await c.execute(
                sessions.update()
                .where(sessions.c.id == run.id)
                .values(virtual_now=run.virtual_now + timedelta(days=1))
            )
        return await script(**kwargs)

    router.call = advance
    with pytest.raises(RoutingError, match="task_expired"):
        await router.route(db, r)
    assert len(script.calls) == 1
