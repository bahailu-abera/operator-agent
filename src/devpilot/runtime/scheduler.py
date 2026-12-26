import asyncio

from sqlalchemy import select

from devpilot.control.approvals import poll_pending
from devpilot.control.kill_switch import state
from devpilot.domain.tasks import Task
from devpilot.observability.console import failure
from devpilot.persistence.models import jobs, sessions
from devpilot.persistence.repositories import get, update

from .dispatcher import dispatch
from .tasks import enqueue_task


async def heartbeat(db, bindings=None):
    async with db.begin() as c:
        ctrl = await state(c)
        if not ctrl.active or ctrl.stopped:
            return
        run = await get(c, sessions, ctrl.active)

        if run.body.get("market_state", "ready") != "ready":
            return
        due = (
            select(jobs)
            .where(
                jobs.c.run_id == run.id,
                jobs.c.status == "scheduled",
                jobs.c.due_at <= run.virtual_now,
            )
            .limit(25)
            .with_for_update(skip_locked=True)
        )
        for job in (await c.execute(due)).mappings():
            task = Task(
                id=job.id,
                run_id=run.id,
                deadline=run.body.get("deadline_at"),
                **(job.body or {"agent": "lead", "objective": "Review pipeline"}),
            )
            await enqueue_task(c, task)
            await update(c, jobs, job.id, status="released")
        from devpilot.persistence.models import approvals

        await c.execute(
            approvals.update()
            .where(
                approvals.c.run_id == run.id,
                approvals.c.status.in_(["approved", "pending"]),
                approvals.c.expires_at <= run.virtual_now,
            )
            .values(status="expired")
        )
        await dispatch(c, run, bindings)


async def worker(db, discover, interval, executor):
    async def repeat(name, operation):
        while True:
            try:
                await operation()
            except Exception as exc:  # noqa: BLE001 - Keep independent worker cycles alive.
                failure("worker.failed", exc, stage=name)
            await asyncio.sleep(interval)

    async def discovery():
        await discover()
        from devpilot.integrations.market import Market

        if isinstance(executor.gateway.bindings, Market):
            await executor.gateway.bindings.bootstrap(executor.gateway.cipher)

    async def ingest():
        await heartbeat(db, executor.gateway.bindings.events)
        async with db.begin() as c:
            await executor.gateway.memory.repair(c)

    async with asyncio.TaskGroup() as group:
        for name, operation in (
            ("discovery", discovery),
            ("approval", lambda: poll_pending(executor.gateway)),
            ("market_sync", executor.gateway.sync_market),
            ("inbox", ingest),
            ("task", executor.work),
        ):
            group.create_task(repeat(name, operation))
