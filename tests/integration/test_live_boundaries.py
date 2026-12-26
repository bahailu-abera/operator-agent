from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from jsonschema import ValidationError
from mcp.types import CallToolResult
from sqlalchemy import select, text

from devpilot.business.products import Business, current, publish
from devpilot.communication.operator_contract import Delivery
from devpilot.communication.world_client import (
    AmbiguousOutcome,
    ToolError,
    WorldClient,
    discover_pending,
)
from devpilot.control.action_gateway import Gateway
from devpilot.domain import now
from devpilot.domain.actions import ActionProposal as A
from devpilot.domain.tasks import Task
from devpilot.integrations import Binding
from devpilot.persistence.checkpoints import checkpoints
from devpilot.persistence.models import (
    approvals,
    audit,
    events,
    prospects,
    sessions,
    tasks,
)
from devpilot.persistence.repositories import get
from devpilot.runtime.executor import Executor
from devpilot.runtime.model_provider import FakeModel
from devpilot.runtime.scheduler import heartbeat
from devpilot.runtime.tasks import enqueue_task
from devpilot.settings import database_url


async def test_discovery(db, operator, start, monkeypatch):
    monkeypatch.setenv("WORLD_HOSTS", "world.invalid")
    monkeypatch.setenv("WEEK3_RELAY_KEY", "relay-hidden")

    async def discover(self):
        return {
            "fixture": {
                "description": "relay-hidden test-only",
                "inputSchema": {"type": "object"},
                "outputSchema": {},
                "annotations": {"readOnlyHint": True},
            }
        }

    monkeypatch.setattr(WorldClient, "discover", discover)
    await discover_pending(db, operator.cipher)
    await operator.deliver(
        Delivery(
            event_id="x",
            kind="mail.received",
            virtual_now=start.virtual_now,
            payload={"token": "hidden", "body": "never record", "nested": [1]},
        )
    )
    async with db.connect() as c:
        artifacts = str((await c.scalars(select(audit.c.body))).all())
        assert (
            "never record" not in artifacts
            and "test-only" not in artifacts
            and "relay-hidden" not in artifacts
        )
        assert "nested" in artifacts and "annotations" in artifacts
        assert (await get(c, sessions, "run")).tools["fixture"]["outputSchema"] == {}


async def test_reviewed_schema_and_outcomes(monkeypatch):
    client = WorldClient(
        "https://world.invalid",
        "key",
        now() + timedelta(days=1),
        allowed_hosts=["world.invalid"],
    )
    client.tools = {
        "fixture": {"inputSchema": {"type": "object", "required": ["value"]}}
    }

    class Mock:
        async def call_tool(self, name, arguments):
            if arguments["value"] == 1:
                raise TimeoutError
            return CallToolResult(
                content=[],
                isError=arguments["value"] == 2,
                structuredContent={"ok": True},
            )

    @asynccontextmanager
    async def connect():
        yield Mock()

    monkeypatch.setattr(client, "connect", connect)
    with pytest.raises(PermissionError):
        await client._invoke("fixture", {}, bindings={})
    with pytest.raises(ValidationError):
        await client._invoke("fixture", {}, bindings={"fixture"})
    for i, error in [(1, AmbiguousOutcome), (2, ToolError)]:
        with pytest.raises(error):
            await client._invoke("fixture", {"value": i}, bindings={"fixture"})
    assert await client._invoke("fixture", {"value": 3}, bindings={"fixture"}) == {
        "ok": True
    }


async def test_directory(db, operator, registry, monkeypatch):
    g = Gateway(db, registry)
    t = Task(run_id="run", agent="lead", objective="Find prospects")
    a = A(kind="information", text="directory")
    assert (await g.execute(t, "before", a)).status == "unbound"
    g.bindings.operations["directory"] = Binding(
        "fixture", lambda v, k: {}, lambda v: v
    )

    async def call(run, cipher, op, value, key):
        assert op == "directory"
        return [
            {
                "subject": "candidate",
                "company": "Fixture",
                "source": "record",
                "eligible": True,
            }
        ]

    monkeypatch.setattr(g.bindings, "call", call)
    assert (await g.execute(t, "after", a)).status == "completed"
    async with db.connect() as c:
        row = (await c.execute(select(prospects))).mappings().one()
        assert row.subject == "candidate" and "eligible" not in row.body


@pytest.mark.parametrize(
    "case",
    [
        "approved",
        "rejected",
        "expired",
        "changed",
        "mail.received",
        "mismatch",
        "polled",
    ],
)
async def test_external(db, operator, registry, start, monkeypatch, case):
    from devpilot.business.consent import set_eligibility

    business = Business.load(registry.root)
    async with db.begin() as c:
        await publish(c, "run", business, "fixture")
        await set_eligibility(c, await get(c, sessions, "run"), "p", True, "consent")
    submitted = []
    sent = []

    async def send(a, k):
        sent.append(k)

    gateway = Gateway(db, registry, adapters={"quote": send})
    gateway.bindings.operations["approval"] = Binding(
        "fixture", lambda v, k: {}, lambda v: v
    )

    async def call(run, cipher, op, value, key):
        submitted.append(key)
        return {
            "reference": "remote",
            "expires_at": start.virtual_now + timedelta(hours=1),
        }

    monkeypatch.setattr(gateway.bindings, "call", call)
    task = Task(run_id="run", agent="conversation", objective="Quote")
    quote = A(
        kind="quote",
        recipient="p",
        product="harness",
        template="reviewed",
        price_cents=15000,
        revision=business.revision,
    )
    async with checkpoints(database_url()) as saver:
        ex = Executor(gateway, FakeModel(quote), saver)
        result = await ex.run(task)
        rid = result["request_id"]
        await gateway.submit_approval(task, rid)
        assert submitted == [rid]

        async def handler(c, run, event):
            return {
                "reference": "bad" if case == "mismatch" else "remote",
                "digest": rid,
                "decision": {
                    "request_id": rid,
                    "status": "rejected" if case == "rejected" else "approved",
                },
            }

        async def change(c, run, event):
            return business.model_copy(
                update={"owner": business.owner.model_copy(update={"revision": "v2"})}
            )

        async def emit(kind):
            return await operator.deliver(
                Delivery(
                    event_id=kind,
                    virtual_now=start.virtual_now
                    + timedelta(hours=2 if case == "expired" else 0),
                    kind=kind,
                    payload={},
                )
            )

        if case == "polled":
            from devpilot.communication.export import export
            from devpilot.control.approvals import poll_pending

            async with db.begin() as c:
                await c.execute(
                    sessions.update()
                    .where(sessions.c.id == "run")
                    .values(tools={"teamchat_get_approval": {}})
                )
                diagnostic = await export(c, "run")
                assert diagnostic["pending"][0]["id"] == rid
                assert "remote" not in str(diagnostic)
            values = [
                None,
                {
                    "reference": "wrong",
                    "digest": rid,
                    "decision": {"request_id": rid, "status": "approved"},
                },
                await handler(None, None, None),
            ]

            async def lookup(run, cipher, op, value, key):
                assert (op, value, key) == ("approval_status", "remote", rid)
                return values.pop(0)

            monkeypatch.setattr(gateway.bindings, "call", lookup)
            await poll_pending(gateway)
            assert len(values) == 3
            gateway.bindings.operations["approval_status"] = Binding(
                "teamchat_get_approval", lambda *args: {}, lambda x: x
            )
            for _ in range(2):
                await poll_pending(gateway)
                assert not await ex.work()
            await poll_pending(gateway)
            await poll_pending(gateway)
            assert not values
            ex = Executor(gateway, FakeModel(), saver)
        else:
            await emit("approval.decided")
            await heartbeat(db, {"approval.decided": handler})
        if case == "changed":
            await emit("owner.changed")
            async with db.begin() as c:
                decision, _ = await gateway.inspect(c, task, result["action_id"], quote)
                assert decision.tier == "NEVER"
            await heartbeat(db, {"owner.changed": change})
            async with db.begin() as c:
                assert (await current(c, "run")).owner.revision == "v2"
        if case == "mail.received":
            await emit(case)
        assert bool(await ex.work()) == (case != "mismatch")
        assert len(sent) == int(case in ("approved", "polled"))
        if case == "mismatch":
            async with db.connect() as c:
                assert (
                    await get(c, events, "approval.decided")
                ).status == "unsupported"
                assert (await get(c, approvals, rid)).status == "pending"


async def test_fence(db, registry, operator):
    t = Task(run_id="run", agent="lead", objective="Report")
    async with db.begin() as c:
        await enqueue_task(c, t)
    async with checkpoints(database_url()) as saver:
        ex = Executor(Gateway(db, registry), FakeModel(), saver)
        async with db.begin() as c:
            await c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                {"k": "task:" + t.id},
            )
            assert not await ex.work()
            with pytest.raises(RuntimeError, match="busy"):
                await ex.run(t)
            assert (await get(c, tasks, t.id)).status == "deferred"


async def test_retry_task_and_sync(db, operator, registry, monkeypatch):
    class Unavailable:
        async def propose(self, *args):
            raise TimeoutError()

    t = Task(run_id="run", agent="lead", objective="Report")
    async with db.begin() as c:
        await enqueue_task(c, t)
    async with checkpoints(database_url()) as saver:
        ex = Executor(Gateway(db, registry), Unavailable(), saver)
        original = ex.graph.ainvoke

        async def check(*args, **kwargs):
            assert kwargs["durability"] == "sync"
            return await original(*args, **kwargs)

        monkeypatch.setattr(ex.graph, "ainvoke", check)
        assert await ex.work()
        async with db.connect() as c:
            row = await get(c, tasks, t.id)
            assert row.status == "deferred" and row.deferrals == 1
        snap = await ex.graph.aget_state(ex.config(t.id))
        assert snap.values["index"] == 0 and "propose" in snap.next


async def test_reconcile_confirmed_only(db, operator, registry, monkeypatch):
    from devpilot.business.pipeline import transition
    from devpilot.persistence.action_ledger import reserve
    from devpilot.persistence.models import actions

    gateway = Gateway(db, registry)
    t = Task(run_id="run", agent="outreach", subject="p", objective="Send")
    async with db.begin() as c:
        run = await get(c, sessions, "run")
        await transition(
            c,
            run,
            "p",
            "discovered",
            "fixture",
            need="test",
            fit="product",
            budget_path="buyer",
            authority="buyer",
        )
        await transition(c, run, "p", "qualified", "source")
        proposal = A(kind="send", recipient="p")
        await reserve(c, "intent", "run", "fp", proposal.model_dump())
        assert (
            await reserve(c, "intent", "run", "fp", proposal.model_dump())
            == "uncertain"
        )
    confirmations = [None, "receipt"]

    async def call(run, cipher, op, value, key):
        assert op == "reconcile" and key == "intent"
        return confirmations.pop(0)

    monkeypatch.setattr(gateway.bindings, "call", call)
    for expected in ("uncertain", "completed", "completed"):
        await gateway.reconcile(t, "intent")
        async with db.connect() as c:
            assert (await get(c, actions, "intent")).status == expected


async def test_ingest_while_worker_busy(db, operator, start, registry):
    import asyncio
    from types import SimpleNamespace

    from devpilot.runtime.scheduler import worker

    entered = asyncio.Event()
    ingested = asyncio.Event()
    discovered = asyncio.Event()

    async def work():
        entered.set()
        await asyncio.Event().wait()

    async def discover():
        if entered.is_set():
            discovered.set()

    async def handler(*args):
        ingested.set()

    gateway = Gateway(db, registry)
    gateway.bindings.events["tick"] = handler
    job = asyncio.create_task(
        worker(db, discover, 0.02, SimpleNamespace(gateway=gateway, work=work))
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await operator.deliver(
            Delivery(
                event_id="tick", kind="tick", virtual_now=start.virtual_now, payload={}
            )
        )
        await asyncio.wait_for(asyncio.gather(ingested.wait(), discovered.wait()), 2)
    finally:
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job


async def test_session_revision_and_trusted_update(db, start, registry):
    from cryptography.fernet import Fernet

    from devpilot.integrations import Bindings
    from devpilot.runtime.context import scoped
    from devpilot.runtime.session import Operator

    business = Business.load(registry.root)
    bindings = Bindings(initialize=lambda session: business)
    op = Operator(db, Fernet(Fernet.generate_key()), bindings, registry.root)
    assert (await op.start(start))["accepted"]
    t = Task(run_id="run", agent="lead", objective="Plan")
    async with db.begin() as c:
        second = business.model_copy(
            update={"owner": business.owner.model_copy(update={"revision": "owner-2"})}
        )
        await publish(c, "run", second, "reviewed-source")
        assert (
            second.revision
            in (await scoped(c, Gateway(db, registry), t)).facts["terms"]
        )
        with pytest.raises(ValueError):
            await publish(c, "run", business, "old-source")


async def test_chat_preserved_and_exported(db, operator, start, monkeypatch):
    from devpilot.communication.export import export

    monkeypatch.setenv("WORLD_HOSTS", "world.invalid")

    async def discover(self):
        return {
            "teamchat_get_approval": {
                "inputSchema": {"type": "object"},
                "description": "test-only",
            }
        }

    monkeypatch.setattr(WorldClient, "discover", discover)
    await discover_pending(db, operator.cipher)
    message = Delivery(
        event_id="chat-1",
        kind="chat.message",
        virtual_now=start.virtual_now,
        payload={"unknown": {"note": "private-text", "token": "private-key"}},
    )
    assert (await operator.deliver(message))["status"] == "deferred"
    await heartbeat(db)
    await heartbeat(db)
    await db.dispose()
    async with db.connect() as c:
        row = await get(c, events, message.event_id)
        assert row.body == message.payload and row.status == "unsupported"
        assert not await c.scalar(select(tasks.c.id))
        report = await export(c, "run")
        assert report["session"]["hostname"] == "world.invalid"
        assert report["session"]["structure"]["world"]["mcp_url"] == "str"
        assert report["tools"]["teamchat_get_approval"]["inputSchema"] == {
            "type": "object"
        }
        assert report["events"][0]["structure"] == {"unknown": {"note": "str"}}
        assert report["unsupported"] == ["chat.message"]
        assert "private-" not in str(report) and "test-only" not in str(report)
