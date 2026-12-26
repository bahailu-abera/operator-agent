import pytest
from pydantic import ValidationError

from devpilot.business.products import Business
from devpilot.communication.operator_server import describe, server
from devpilot.control.policy import evaluate
from devpilot.domain import now
from devpilot.domain.actions import ActionProposal
from devpilot.runtime.registry import Registry
from devpilot.runtime.virtual_clock import advance, due_after


def test_registry_and_instructions(registry):
    assert len(registry.agents) == 5
    (registry.root / "config/agents/lead.yaml").write_text("id: invalid")
    with pytest.raises(ValidationError):
        Registry(registry.root)


def test_model_cannot_authorize():
    with pytest.raises(ValidationError):
        ActionProposal(kind="send", tier="ACT", approved=True)


async def test_operator_tools():
    assert describe() == {
        "contract": "operator",
        "contract_version": "1",
        "name": "DevPilot",
        "version": "0.1.0",
    }
    tools = await server(None).list_tools()
    assert {t.name for t in tools} == {
        "describe",
        "start_session",
        "deliver",
        "status",
        "stop",
    }
    assert (
        next(t for t in tools if t.name == "describe").inputSchema["properties"] == {}
    )


def test_virtual_clock():
    t = now()
    assert advance(due_after(t, 3), t) == due_after(t, 3)


def test_policy(registry):
    b = Business.load(registry.root)

    def tier(role, kind, **kwargs):
        return evaluate(
            registry.agents[role],
            ActionProposal(kind=kind, **kwargs),
            b,
            running=True,
            consent=True,
        ).tier

    assert tier("lead", "report") == "TELL"
    assert tier("research", "qualify") == "ACT"
    assert tier("lead", "order") == "NEVER"
    assert (
        tier(
            "delivery",
            "order",
            recipient="p",
            product="harness",
            price_cents=15000,
            revision=b.revision,
        )
        == "WAIT"
    )
    assert (
        tier(
            "outreach",
            "send",
            template="reviewed",
            recipient="p",
            revision=b.revision,
            product="harness",
            claim="missing",
        )
        == "NEVER"
    )
