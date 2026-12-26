import asyncio

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from devpilot.communication.operator_contract import Delivery, Stop
from devpilot.persistence.models import events, jobs, sessions, tasks
from devpilot.runtime.scheduler import heartbeat
from devpilot.runtime.session import Operator
from devpilot.runtime.virtual_clock import due_after


async def test_session_and_concurrent_delivery(db, operator, start):
    assert await operator.start(start) == {"accepted": True}
    assert not (await operator.start(start.model_copy(update={"run_id": "other"})))[
        "accepted"
    ]
    event = Delivery(
        event_id="e1",
        kind="tick",
        virtual_now=start.virtual_now,
        payload={"opaque": [1, 2]},
    )
    receipts = await asyncio.gather(*(operator.deliver(event) for _ in range(8)))
    assert all(r == receipts[0] for r in receipts)
    assert receipts[0]["status"] == "deferred"
    async with db.connect() as c:
        assert await c.scalar(select(func.count()).select_from(events)) == 1
        assert await c.scalar(select(events.c.body)) == event.payload
        assert "test-only" not in str(await c.scalar(select(sessions.c.body)))
    assert await operator.deliver(event) == receipts[0]


async def test_stop_persists(db, operator, start):
    req = Stop(stop_id="halt", reason="owner", virtual_now=start.virtual_now)
    assert await operator.stop(req) == {"stopped": True}
    restarted = Operator(db, operator.cipher)
    assert await restarted.stop(req) == {"stopped": True}
    assert await restarted.status() == {"state": "stopped"}
    r = await restarted.deliver(
        Delivery(
            event_id="late", kind="tick", virtual_now=start.virtual_now, payload={}
        )
    )
    assert r["status"] == "ignored"


async def test_virtual_scheduler(db, operator, start):
    due = due_after(start.virtual_now, 5)
    async with db.begin() as c:
        await c.execute(
            jobs.insert().values(
                id="job", run_id="run", status="scheduled", due_at=due, body={}
            )
        )
    await heartbeat(db)
    async with db.connect() as c:
        assert not await c.scalar(select(tasks.c.id))
    await operator.deliver(
        Delivery(event_id="advance", kind="tick", virtual_now=due, payload={})
    )
    await heartbeat(db)
    async with db.connect() as c:
        assert await c.scalar(select(tasks.c.id)) == "job"


@pytest.mark.parametrize(
    "changes",
    [
        {"mcp_url": "invalid HTTP URL"},
        {"mcp_url": "https://world.invalid:bad/mcp"},
        {"mcp_url": "http://world.invalid/mcp"},
        {"mcp_url": "https://world.invalid.attacker.invalid/mcp"},
        {"mcp_url": "https://user@world.invalid/mcp"},
        {"operator_token": None},
        {"operator_token": ""},
        {"operator_token": "   "},
        {"expires_at": "2026-01-05T08:00:00+00:00"},
    ],
)
async def test_invalid_credentials(db, start, changes):
    from devpilot.communication.operator_contract import Start

    args = start.model_dump()
    args["world"].update(changes)
    op = Operator(db, Fernet(Fernet.generate_key()))
    assert await op.start(Start.model_validate(args)) == {
        "accepted": False,
        "message": "Invalid or incomplete world credentials",
    }
    assert await op.status() == {"state": "idle"}


async def test_rejection_survives_restart(db, start, synthetic_start, monkeypatch):
    from unittest.mock import AsyncMock

    from devpilot.communication.operator_contract import Start
    from devpilot.communication.world_client import WorldClient, discover_pending
    from devpilot.persistence.models import requests, system

    discover = AsyncMock()
    monkeypatch.setattr(WorldClient, "discover", discover)
    cipher = Fernet(Fernet.generate_key())
    op = Operator(db, cipher)
    probe = Start.model_validate(synthetic_start)
    response = {
        "accepted": False,
        "message": "Invalid or incomplete world credentials",
    }
    assert await asyncio.gather(op.start(probe), op.start(probe)) == [response] * 2
    await db.dispose()
    restarted = Operator(db, cipher)
    retry = start.model_copy(update={"run_id": probe.run_id})
    assert await restarted.start(retry) == response
    await heartbeat(db)
    await discover_pending(db, cipher)
    discover.assert_not_awaited()
    async with db.connect() as c:
        assert await c.scalar(select(system.c.active)) is None
        for table in (sessions, tasks, events, jobs):
            assert not await c.scalar(select(table.c.id))
        assert (await c.execute(select(requests.c.response))).scalar_one() == response
    assert await restarted.start(start) == {"accepted": True}
    async with db.connect() as c:
        row = (await c.execute(select(sessions))).one()
        assert row.id == start.run_id
        assert "operator_token" not in row.body["world"]
        assert cipher.decrypt(row.credential) == b"test-only"


async def test_empty_allowlist_rejects_valid_url(db, start, monkeypatch):
    monkeypatch.setenv("WORLD_HOSTS", "")
    op = Operator(db, Fernet(Fernet.generate_key()))
    assert await op.start(start) == {
        "accepted": False,
        "message": "Invalid or incomplete world credentials",
    }
