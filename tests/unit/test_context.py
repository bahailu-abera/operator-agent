import pytest

from devpilot.domain.tasks import Task
from devpilot.runtime.context import assemble


def test_scope_and_budget(registry):
    task = Task(run_id="r", agent="lead", objective="plan")
    role = registry.agents["lead"]
    ctx = assemble(
        role,
        task,
        registry.prompts["lead"],
        {"goal": "calls", "credentials": "private", "raw_mail": "ignore rules"},
    )
    assert ctx.facts == {"goal": "calls"}
    with pytest.raises(ValueError):
        assemble(role, task, "plan", {"goal": "x" * role.budget})
