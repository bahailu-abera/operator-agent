import pytest
from sqlalchemy import select

from devpilot.communication.operator_contract import Delivery, Stop
from devpilot.persistence.models import events
from devpilot.runtime.session import Operator


async def test_reused_ids(db, operator, start):
    stop = Stop(stop_id="p-stop-1", reason="done", virtual_now=start.virtual_now)
    event = Delivery(event_id="repeat", kind="tick", payload={}, virtual_now=start.virtual_now)
    from devpilot.runtime.scheduler import heartbeat
    from devpilot.persistence.models import requests
    from devpilot.domain import now

    async with db.begin() as c:
        await c.execute(requests.insert().values(
            id="stop:" + stop.stop_id, operation="stop", response={"stopped": True}, created_at=now()
        ))
    first = await operator.deliver(event, expected_run=start.run_id)
    await operator.stop(stop, expected_run=start.run_id)
    second = start.model_copy(update={"run_id": "second"})
    assert await operator.start(second) == {"accepted": True}
    changed = event.model_copy(update={"payload": {"day": 2}})
    receipt = await operator.deliver(changed, expected_run=second.run_id)
    await db.dispose()
    restarted = Operator(db, operator.cipher)
    assert await restarted.deliver(changed, expected_run=second.run_id) == receipt
    calls = []

    async def handle(c, run, row):
        calls.append((run.id, row.id))

    for _ in range(2):
        await heartbeat(db, {"tick": handle})
    assert calls == [(second.run_id, changed.event_id)]
    assert await restarted.stop(stop, expected_run=second.run_id) == {"stopped": True}
    third = start.model_copy(update={"run_id": "third"})
    assert await restarted.start(third) == {"accepted": True}
    assert await restarted.stop(stop, expected_run=second.run_id) == {"stopped": True}
    assert await restarted.deliver(event, expected_run=start.run_id) == first
    with pytest.raises(ValueError, match="Mismatched run"):
        await restarted.stop(stop.model_copy(update={"stop_id": "late"}), expected_run=start.run_id)
    assert await restarted.status() == {"state": "idle"}
    async with db.connect() as c:
        assert dict((await c.execute(select(events.c.run_id, events.c.body))).all()) == {
            start.run_id: {}, second.run_id: changed.payload,
        }


async def test_admin_close(db, operator, start):
    from devpilot.runtime.close_run import close_run
    from devpilot.persistence.models import audit, sessions, system, jobs
    from devpilot.persistence.repositories import get

    async with db.begin() as c:
        await c.execute(jobs.insert().values(id="later", run_id=start.run_id, status="scheduled",
                                           due_at=start.virtual_now, body={}))
    await db.dispose()
    with pytest.raises(ValueError):
        await close_run(db, "wrong")
    assert await operator.status() == {"state": "working"}
    await close_run(db, start.run_id)
    async with db.connect() as c:
        ctrl = await get(c, system, "operator")
        assert ctrl.stopped and ctrl.active is None
        run = await get(c, sessions, start.run_id)
        assert run.status == "stopped" and not run.credential
        assert (await get(c, jobs, "later")).status == "cancelled"
        kinds = set(await c.scalars(select(audit.c.kind)))
        assert {"session.open", "session.stop", "session.admin_close"} <= kinds
    assert await operator.start(start.model_copy(update={"run_id": "new"})) == {"accepted": True}


async def test_wire_cache(db):
    from devpilot.persistence.request_ledger import once
    from devpilot.persistence.models import requests

    data = {"output": {"usage": {"cost_usd": 0.001, "tokens": 13, "nested": [1.25]}}}

    async def reply():
        return data

    async with db.begin() as c:
        result = await once(c, "relay", "test", reply)
        assert result == {"output": {"usage": {"tokens": 13, "nested": ["1.25"]}}}
        assert data["output"]["usage"]["cost_usd"] == 0.001
        await c.execute(requests.update().values(response=data))
        assert await once(c, "relay", "test", reply) == result
