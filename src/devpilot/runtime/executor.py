from datetime import timedelta

from langgraph.types import Command
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from devpilot.control.approvals import decide
from devpilot.domain import now
from devpilot.domain.tasks import Task
from devpilot.graphs.builder import build
from devpilot.models.exceptions import Retryable, RoutingError
from devpilot.observability.audit import record
from devpilot.observability.console import failure
from devpilot.persistence.models import approvals, tasks
from devpilot.persistence.repositories import get, update

from .tasks import claim, finish


class Executor:
    def __init__(self, gateway, provider, saver):
        self.db = gateway.db
        self.gateway = gateway
        self.graph = build(gateway, provider, saver)

    def config(self, task_id):
        return {"configurable": {"thread_id": task_id}, "recursion_limit": 250}

    async def _run(self, task):
        body = task.model_dump(mode="json")
        async with self.db.begin() as c:
            await c.execute(
                insert(tasks)
                .values(id=task.id, run_id=task.run_id, status="running", body=body)
                .on_conflict_do_nothing()
            )
            if Task.model_validate((await get(c, tasks, task.id)).body) != task:
                raise ValueError("Task ID reused")
        cfg = self.config(task.id)
        snapshot = await self.graph.aget_state(cfg)
        if snapshot.values:
            if not snapshot.next or "pause" in snapshot.next:
                return snapshot.values
            return await self.graph.ainvoke(None, cfg, durability="sync")
        return await self.graph.ainvoke({"task": body}, cfg, durability="sync")

    async def _resume(self, task_id, decision):
        cfg = self.config(task_id)
        snapshot = await self.graph.aget_state(cfg)
        if (
            "pause" not in snapshot.next
            or snapshot.values["request_id"] != decision.request_id
        ):
            raise ValueError("No matching interrupt")
        await decide(self.db, decision)
        return await self.graph.ainvoke(
            Command(resume=decision.request_id), cfg, durability="sync"
        )

    async def settle(self, identity, result):
        if result.get("request_id"):
            snapshot = await self.graph.aget_state(self.config(identity))
            if "pause" in snapshot.next:
                async with self.db.begin() as c:
                    await record(
                        c,
                        result["task"]["run_id"],
                        "graph.interrupted",
                        task=identity,
                        approval=result["request_id"],
                    )
                    await c.execute(
                        tasks.update()
                        .where(tasks.c.id == identity, tasks.c.status != "cancelled")
                        .values(status="waiting", lease=None)
                    )
        async with self.db.begin() as c:
            await self.gateway.memory.repair(c)
        return result

    async def run(self, task):
        return await self.execute_locked(task)

    async def resume(self, task_id, decision):
        async with self.db.connect() as c:
            row = await get(c, tasks, task_id)
        return await self.execute_locked(
            Task.model_validate(row.body), decision=decision
        )

    async def execute_locked(self, t, *, decision=None, background=False):
        async with self.db.begin() as fence:
            for key in [
                "task:" + t.id,
                "subject:" + t.run_id + ":" + (t.subject or t.id),
            ]:
                if not await fence.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k,0))"),
                    {"k": key},
                ):
                    if background:
                        await fence.execute(
                            tasks.update()
                            .where(tasks.c.id == t.id, tasks.c.status == "running")
                            .values(
                                status="deferred", lease=now() + timedelta(seconds=2)
                            )
                        )
                        return False
                    raise RuntimeError("Thread busy")
            existing = await get(fence, tasks, t.id)
            if existing and existing.status == "cancelled":
                raise RuntimeError("Cancelled task")
            if existing and Task.model_validate(existing.body) != t:
                raise ValueError("Task ID reused")
            resumed = None
            if decision:
                resumed = decision.request_id
                result = await self._resume(t.id, decision)
            else:
                snapshot = await self.graph.aget_state(self.config(t.id))
                if "pause" in snapshot.next:
                    rid = snapshot.values["request_id"]
                    req = await get(fence, approvals, rid)
                    if req and req.status != "pending":
                        resumed = rid
                        result = await self.graph.ainvoke(
                            Command(resume=rid), self.config(t.id), durability="sync"
                        )
                    elif snapshot.interrupts:
                        result = snapshot.values
                    else:
                        result = await self.graph.ainvoke(
                            None, self.config(t.id), durability="sync"
                        )
                else:
                    result = await self._run(t)
            if resumed:
                await record(
                    fence, t.run_id, "graph.resumed", task=t.id, approval=resumed
                )
            return await self.settle(t.id, result)

    async def work(self):
        async with self.db.begin() as c:
            t = await claim(c)
        if not t:
            return False
        try:
            return (await self.execute_locked(t, background=True)) is not False
        except Exception as exc:
            failure(
                "task.execution_failed",
                exc,
                task_id=t.id,
                agent_id=t.agent,
                run_id=t.run_id,
                event_id=t.event_id,
            )
            async with self.db.begin() as c:
                row = await get(c, tasks, t.id, True)
                if row.status == "cancelled":
                    return True
                if isinstance(exc, Retryable) and row.deferrals < 3:
                    await update(
                        c,
                        tasks,
                        t.id,
                        status="deferred",
                        lease=now() + timedelta(seconds=30 * 2**row.deferrals),
                        deferrals=row.deferrals + 1,
                    )
                    return True
                await finish(
                    c,
                    t,
                    "failed",
                    {
                        "detail": type(exc).__name__,
                        "reason": exc.code
                        if isinstance(exc, RoutingError)
                        else "execution",
                    },
                )
            if not isinstance(exc, RoutingError):
                raise
            return True
