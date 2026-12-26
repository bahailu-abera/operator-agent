import asyncio
import os
from typing import Literal

from pydantic import AwareDatetime

from devpilot.communication.world_client import WorldUnavailable, approved_hostname
from devpilot.control.kill_switch import state
from devpilot.domain import ID, Contract, now
from devpilot.observability.audit import record
from devpilot.observability.console import correlate, emit, failure, operation
from devpilot.persistence.event_queue import enqueue
from devpilot.persistence.models import sessions, system
from devpilot.persistence.repositories import get, update
from devpilot.persistence.request_ledger import once

from .virtual_clock import advance


class OperatorSession(Contract):
    run_id: ID
    status: Literal["open", "stopped"]
    virtual_now: AwareDatetime
    created_at: AwareDatetime


async def close_active(c, run_id, virtual_now=None):
    """Caller holds the system row lock and has verified the active run."""
    from devpilot.persistence.models import actions, approvals, events, jobs, tasks

    run = await get(c, sessions, run_id, True)
    if not run or run.status != "open":
        raise ValueError("Session is not open")
    await update(c, system, "operator", stopped=True, active=None)
    await update(
        c, sessions, run.id, status="stopped", credential=b"",
        virtual_now=advance(run.virtual_now, virtual_now or run.virtual_now),
    )
    for table, pending, terminal in (
        (tasks, ["queued", "running", "waiting", "deferred"], "cancelled"),
        (jobs, ["scheduled"], "cancelled"),
        (events, ["queued"], "cancelled"),
        (approvals, ["pending", "approved"], "expired"),
        (actions, ["market_pending"], "market_cancelled"),
    ):
        await c.execute(
            table.update().where(table.c.run_id == run.id, table.c.status.in_(pending))
            .values(status=terminal)
        )
    await record(c, run.id, "session.stop")


class Operator:
    def __init__(self, db, cipher, bindings=None, root=None):
        self.bindings, self.root = bindings, root
        self.db, self.cipher = db, cipher

    async def start(self, input):
        with correlate(run_id=input.run_id), operation("session.start"):
            response = await self._start(input)
            emit(
                "session.accepted" if response["accepted"] else "session.rejected",
                reason=response.get("message"),
            )
            return response

    async def _start(self, input):
        emit("session.transaction.begin")
        async with asyncio.timeout(55), self.db.begin() as c:
            with operation("session.state_lock"):
                ctrl = await state(c)

            async def create():
                world = input.world
                secret = world.operator_token
                credential = secret.get_secret_value() if secret else ""
                try:
                    hostname = approved_hostname(
                        world.mcp_url, os.getenv("WORLD_HOSTS", "").split(",")
                    )
                except WorldUnavailable as exc:
                    failure(
                        "world.hostname.rejected",
                        exc,
                        reason="invalid_url_or_unapproved_origin",
                    )
                    hostname = None
                expired = world.expires_at <= now()
                emit(
                    "world.hostname.checked",
                    hostname=hostname,
                    approved=bool(hostname),
                    credential_present=bool(credential.strip()),
                    expired=expired,
                )
                if not hostname or not credential.strip() or expired:
                    return {
                        "accepted": False,
                        "message": "Invalid or incomplete world credentials",
                    }
                if ctrl.active and not ctrl.stopped:
                    return {"accepted": False, "message": "Another run is open"}
                session = OperatorSession(
                    run_id=input.run_id,
                    status="open",
                    virtual_now=input.virtual_now,
                    created_at=now(),
                )
                body = input.model_dump(
                    mode="json", exclude={"world": {"operator_token"}}
                )
                from devpilot.integrations.market import Market

                if isinstance(self.bindings, Market):
                    body["market_state"] = "loading"
                with operation("session.encrypt"):
                    token = self.cipher.encrypt(credential.encode())
                with operation("session.insert"):
                    await c.execute(
                        sessions.insert().values(
                            id=session.run_id,
                            status=session.status,
                            virtual_now=session.virtual_now,
                            created_at=session.created_at,
                            body=body,
                            credential=token,
                        )
                    )
                if self.bindings is not None:
                    from devpilot.business.products import publish

                    with operation("session.business"):
                        await publish(
                            c,
                            input.run_id,
                            self.bindings.business(input, self.root),
                            "session",
                        )
                with operation("session.activate"):
                    await update(
                        c, system, "operator", active=input.run_id, stopped=False
                    )
                from devpilot.communication.diagnostics import sanitize, shape

                with operation("session.audit"):
                    await record(
                        c,
                        input.run_id,
                        "session.open",
                        hostname=sanitize(hostname, credential),
                        structure=sanitize(
                            shape(input.model_dump(mode="json", exclude_unset=True)),
                            credential,
                        ),
                    )
                return {"accepted": True}

            with operation("session.ledger"):
                result = await once(c, "start", input.run_id, create, input.run_id)
            emit("session.transaction.commit")
            return result

    async def deliver(self, input, *, expected_run=None):
        emit(
            "event.received",
            run_id=expected_run,
            event_id=input.event_id,
            kind=input.kind,
        )
        async with asyncio.timeout(55), self.db.begin() as c:
            ctrl = await state(c)

            scope = expected_run if expected_run is not None else ctrl.active

            async def accept():
                if scope != ctrl.active:
                    raise ValueError("Mismatched run")
                if not ctrl.active or ctrl.stopped:
                    return {
                        "event_id": input.event_id,
                        "status": "ignored",
                        "summary": "No open session",
                    }
                run = await get(c, sessions, ctrl.active)
                await update(
                    c,
                    sessions,
                    run.id,
                    virtual_now=advance(run.virtual_now, input.virtual_now),
                )
                from devpilot.communication.diagnostics import capture

                await capture(
                    c, run, input, self.cipher.decrypt(run.credential).decode()
                )
                result = await enqueue(c, run.id, input)
                if "market_state" in run.body:
                    from devpilot.integrations.market_events import on_accept

                    await on_accept(c, run, input)
                await record(
                    c,
                    run.id,
                    "event.accepted",
                    event_id=input.event_id,
                    status=result["status"],
                )
                return result

            if scope is None:
                return await accept()
            return await once(c, "deliver", input.event_id, accept, scope)

    async def stop(self, input, *, expected_run=None):
        async with asyncio.timeout(13), self.db.begin() as c:
            ctrl = await state(c)

            scope = expected_run if expected_run is not None else ctrl.active

            async def close():
                if scope != ctrl.active:
                    raise ValueError("Mismatched run")
                await close_active(c, scope, input.virtual_now)
                emit("session.kill_switch", run_id=scope, stop_id=input.stop_id, stopped=True)
                return {"stopped": True}

            if scope is None:
                return {"stopped": ctrl.stopped}
            response = await once(c, "stop", input.stop_id, close, scope)
        emit(
            "session.stop_response",
            run_id=scope,
            stop_id=input.stop_id,
            stopped=response["stopped"],
        )
        return response

    async def status(self):
        from sqlalchemy import select

        from devpilot.persistence.models import events, jobs, tasks

        async with asyncio.timeout(4), self.db.connect() as c:
            ctrl = await state(c, False)
            if ctrl.stopped:
                return {"state": "stopped"}
            pending = await c.scalar(
                select(events.c.id)
                .where(events.c.run_id == ctrl.active, events.c.status == "queued")
                .limit(1)
            )
            if ctrl.active and not pending:
                run = await get(c, sessions, ctrl.active)
                pending = await c.scalar(
                    select(tasks.c.id)
                    .where(
                        tasks.c.run_id == ctrl.active,
                        tasks.c.status.in_(
                            ["queued", "running", "waiting", "deferred"]
                        ),
                    )
                    .limit(1)
                ) or await c.scalar(
                    select(jobs.c.id)
                    .where(
                        jobs.c.run_id == ctrl.active,
                        jobs.c.status == "scheduled",
                        jobs.c.due_at <= run.virtual_now,
                    )
                    .limit(1)
                )
            return {"state": "working" if pending else "idle"}
