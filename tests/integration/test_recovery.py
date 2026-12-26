import pytest
from sqlalchemy import select, update

from devpilot.business.consent import key
from devpilot.business.products import Business
from devpilot.control.action_gateway import Gateway
from devpilot.domain.actions import ActionProposal
from devpilot.domain.approvals import ApprovalDecision
from devpilot.domain.tasks import Task
from devpilot.persistence.checkpoints import checkpoints
from devpilot.persistence.models import approvals, consent
from devpilot.runtime.executor import Executor
from devpilot.runtime.model_provider import FakeModel
from devpilot.settings import database_url


@pytest.mark.parametrize("outcome", ["approved", "rejected", "optout"])
async def test_restart_and_resume(db, operator, registry, outcome):
    task = Task(run_id="run", agent="conversation", objective="Quote pilot")
    async with db.begin() as c:
        await c.execute(
            consent.insert().values(id=key("run", "p"), run_id="run", eligible=True)
        )
    proposal = ActionProposal(
        kind="quote",
        recipient="p",
        product="harness",
        price_cents=15000,
        template="reviewed",
        revision=Business.load(registry.root).revision,
    )
    sent = []

    async def adapter(a, k):
        sent.append(k)

    gateway = Gateway(db, registry, adapters={"quote": adapter})
    async with checkpoints(database_url()) as saver:
        ex = Executor(gateway, FakeModel(proposal), saver)
        first = await ex.run(task)
        assert first["__interrupt__"]
        assert not sent
        assert (await ex.run(task))["request_id"] == first["request_id"]
    async with db.begin() as c:
        assert (await c.scalars(select(approvals.c.id))).all() == [first["request_id"]]
        if outcome == "optout":
            await c.execute(update(consent).values(eligible=False))
    async with checkpoints(database_url()) as saver:
        fresh = Executor(gateway, FakeModel(proposal), saver)
        decision = ApprovalDecision(
            request_id=first["request_id"],
            status="rejected" if outcome == "rejected" else "approved",
        )
        end = await fresh.resume(task.id, decision)
        assert (
            end["result"]["status"]
            == {"approved": "completed", "rejected": "rejected", "optout": "blocked"}[
                outcome
            ]
        )
        assert len(sent) == int(outcome == "approved")


async def test_fake_report(db, operator, registry):
    async with checkpoints(database_url()) as saver:
        ex = Executor(Gateway(db, registry), FakeModel(), saver)
        result = await ex.run(Task(run_id="run", agent="lead", objective="Report"))
        assert result["result"]["status"] == "completed"


async def test_step_limit(db, operator, registry):
    step = ActionProposal(kind="report")
    async with checkpoints(database_url()) as saver:
        ex = Executor(Gateway(db, registry), FakeModel(*([step] * 10)), saver)
        result = await ex.run(
            Task(run_id="run", agent="lead", objective="Bounded loop")
        )
        assert result["index"] == registry.agents["lead"].step_limit
