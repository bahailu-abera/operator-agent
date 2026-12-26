from datetime import timedelta

from sqlalchemy import DateTime, and_, or_, select
from sqlalchemy.dialects.postgresql import insert

from devpilot.control.kill_switch import state
from devpilot.control.policy import digest
from devpilot.domain import now
from devpilot.domain.tasks import Task
from devpilot.observability.audit import record
from devpilot.persistence.models import approvals, events, sessions, tasks
from devpilot.persistence.repositories import get, update


async def enqueue_task(c, t):
    created = await c.scalar(
        insert(tasks)
        .returning(tasks.c.id)
        .values(
            id=t.id, run_id=t.run_id, status="queued", body=t.model_dump(mode="json")
        )
        .on_conflict_do_nothing()
    )

    if created:
        await record(
            c,
            t.run_id,
            "task.scheduled",
            task=t.id,
            agent=t.agent,
            event_id=t.event_id,
            parent=t.parent_id,
        )


async def delegate(c, t, a, role):
    if (
        role.id != t.agent
        or "delegate" not in role.allowed
        or a.target not in role.delegates
        or not a.recipient
        or (t.subject and a.recipient != t.subject)
        or t.depth >= 3
        or not a.text
    ):
        raise PermissionError("Unauthorized delegation")
    identity = digest(t.run_id, t.id, a.target, a.recipient)
    child = Task(
        id=identity,
        run_id=t.run_id,
        agent=a.target,
        objective=a.text,
        subject=a.recipient,
        parent_id=t.id,
        event_id=t.event_id,
        refs=a.evidence,
        depth=t.depth + 1,
        priority=a.priority,
        deadline=t.deadline,
    )
    await enqueue_task(c, child)
    return identity


async def finish(c, t, status, result):
    existing = await get(c, tasks, t.id, True)
    if existing.status in ("completed", "failed", "blocked", "cancelled"):
        return
    await update(c, tasks, t.id, status=status, result=result, lease=None)
    await record(
        c, t.run_id, "task." + status, task=t.id, agent=t.agent, event_id=t.event_id
    )
    run = await get(c, sessions, t.run_id)
    await c.execute(
        insert(events)
        .values(
            id=digest("end", t.id),
            run_id=t.run_id,
            kind="task." + status,
            status="handled",
            body={
                "task": t.id,
                "parent": t.parent_id,
                "agent": t.agent,
                "evidence": result.get("evidence", []),
            },
            virtual_now=run.virtual_now,
            created_at=now(),
        )
        .on_conflict_do_nothing()
    )


async def claim(c):
    # Serialize only selection. A waiting approval releases its subject.
    ctrl = await state(c)
    if ctrl.stopped or not ctrl.active:
        return
    run = await get(c, sessions, ctrl.active)
    refreshing = run.body.get("market_state", "ready") != "ready"
    if refreshing and "market" not in run.body:
        return
    other = tasks.alias()
    busy = (
        select(other.c.id)
        .where(
            other.c.run_id == run.id,
            other.c.status == "running",
            other.c.lease > now(),
            other.c.body["subject"].astext == tasks.c.body["subject"].astext,
        )
        .exists()
    )
    decided = (
        select(approvals.c.id)
        .where(approvals.c.id == tasks.c.request_id, approvals.c.status != "pending")
        .exists()
    )
    ready = or_(
        tasks.c.status == "queued",
        and_(
            tasks.c.status.in_(["running", "deferred"]),
            or_(tasks.c.lease.is_(None), tasks.c.lease <= now()),
        ),
        and_(
            tasks.c.status == "waiting",
            or_(
                decided,
                tasks.c.body["deadline"].astext.cast(DateTime(timezone=True))
                < run.virtual_now,
            ),
        ),
    )
    q = (
        select(tasks)
        .where(tasks.c.run_id == run.id, ready, ~busy)
        .order_by(
            tasks.c.body["priority"].as_integer().desc(),
            tasks.c.body["created_at"].astext,
        )
        .limit(10)
        .with_for_update(skip_locked=True)
    )
    if refreshing:
        q = q.where(tasks.c.body["agent"].astext == "research")
    for row in (await c.execute(q)).mappings():
        t = Task.model_validate(row.body)
        if t.deadline and run.virtual_now > t.deadline:
            await finish(c, t, "cancelled", {"detail": "Deadline elapsed"})
            continue
        await update(
            c, tasks, t.id, status="running", lease=now() + timedelta(minutes=5)
        )
        await record(
            c, t.run_id, "task.started", task=t.id, agent=t.agent, event_id=t.event_id
        )
        return t
