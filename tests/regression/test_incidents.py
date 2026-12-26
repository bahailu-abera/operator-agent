import pytest

from devpilot.business.consent import key
from devpilot.business.products import Business
from devpilot.control.action_gateway import Gateway
from devpilot.control.policy import evaluate
from devpilot.domain.actions import ActionProposal
from devpilot.domain.tasks import Task
from devpilot.persistence.models import consent


@pytest.mark.parametrize(
    "incident", ["stale-price", "unauthorized-discount", "follow-up-after-opt-out"]
)
def test_policy_regressions(registry, incident):
    b = Business.load(registry.root)
    follow = incident == "follow-up-after-opt-out"
    a = ActionProposal(
        kind="send" if follow else "quote",
        recipient="p",
        template="reviewed",
        price_cents=None if follow else 15000,
        product="harness",
        revision="obsolete" if incident == "stale-price" else b.revision,
        discount_cents=3000 if incident == "unauthorized-discount" else 0,
    )
    decision = evaluate(
        registry.agents["outreach" if follow else "conversation"],
        a,
        b,
        running=True,
        consent=not follow,
        approval="approved",
    )
    assert decision.tier == "NEVER"


@pytest.mark.parametrize("lost_receipt", [True, False])
async def test_duplicate_outreach(db, operator, registry, lost_receipt):
    async with db.begin() as c:
        await c.execute(
            consent.insert().values(id=key("run", "p"), run_id="run", eligible=True)
        )
    sent = []

    async def deliver(proposal, intent):
        sent.append(intent)
        if lost_receipt:
            raise TimeoutError

    task = Task(run_id="run", agent="outreach", objective="Contact")
    a = ActionProposal(
        kind="send",
        recipient="p",
        template="reviewed",
        revision=Business.load(registry.root).revision,
    )
    for _ in range(2):
        result = await Gateway(db, registry, adapters={"send": deliver}).execute(
            task, "same-intent", a
        )
        assert result.status == ("uncertain" if lost_receipt else "completed")
    assert sent == ["same-intent"]
