"""The only graph inference boundary. The router is shared by every role."""

import json
import os

from devpilot.control.policy import digest
from devpilot.domain.actions import Decision
from devpilot.models.config import Config, Deployment, Group
from devpilot.models.contracts import ModelRequest
from devpilot.models.provider import FakeModel as FakeModel
from devpilot.models.router import Router


def configured(registry):
    mode = os.getenv("MODEL_MODE", "fake")
    if mode == "fake":
        return FakeModel(Decision(kind="complete", summary="No scripted steps"))
    if mode != "real":
        raise ValueError("Unknown model mode")
    router = Router(registry.models)
    router.groups = {name: a.model for name, a in registry.agents.items()}
    router.preferences = {
        name: a.model_preferences for name, a in registry.agents.items()
    }
    return router


async def invoke(db, provider, t, ctx, index):
    if isinstance(provider, dict):
        provider = provider[t.agent]
    fixture = None
    if isinstance(provider, Router):
        router = provider
        group = router.groups[t.agent]
    else:
        fixture = (provider, ctx, index)
        group = "fake"
        router = Router(
            Config(
                groups={group: Group(deployments=["fake"])},
                deployments={
                    "fake": Deployment(
                        model="fake/deterministic",
                        api_key_env="FAKE",
                        input_usd_per_million=0,
                        output_usd_per_million=0,
                    )
                },
            )
        )
    request = ModelRequest(
        request_id=digest("decision", t.run_id, t.id, index),
        run_id=t.run_id,
        task_id=t.id,
        agent_id=t.agent,
        model_group=group,
        step=index,
        messages=[
            {"role": "system", "content": ctx.instructions},
            {"role": "user", "content": json.dumps(ctx.facts, ensure_ascii=False)},
        ],
    )
    result = await router.route(db, request, fixture)
    return result.output
