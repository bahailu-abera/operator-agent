from sqlalchemy.dialects.postgresql import insert

from devpilot.control.policy import digest
from devpilot.domain import now
from devpilot.domain.approvals import ApprovalRequest
from devpilot.observability.audit import record
from devpilot.persistence.models import approvals, decisions
from devpilot.persistence.repositories import get, update


async def request(db, run, action_id, digest, proposal):
    req = ApprovalRequest(
        id=digest, run_id=run, action_id=action_id, digest=digest, proposal=proposal
    )
    async with db.begin() as c:
        created = await c.scalar(
            insert(approvals)
            .returning(approvals.c.id)
            .values(
                id=digest,
                run_id=run,
                digest=digest,
                status="pending",
                body=req.model_dump(mode="json"),
            )
            .on_conflict_do_nothing()
        )
        if created:
            await record(
                c, run, "approval.requested", approval=digest, action=action_id
            )
    return digest


async def decide(db, decision):
    # Internal trusted owner boundary. Never called with an LLM or event payload.
    async with db.begin() as c:
        await apply_decision(c, decision)


async def apply_decision(c, decision):
    row = await get(c, approvals, decision.request_id, True)
    if not row:
        raise ValueError("Unknown approval")
    if row.status == decision.status:
        return
    if row.status != "pending":
        raise ValueError("Already decided")
    await c.execute(
        decisions.insert().values(
            id=digest(row.run_id, decision.id), request_id=row.id, body=decision.model_dump(mode="json")
        )
    )
    await update(c, approvals, row.id, status=decision.status)
    created = ApprovalRequest.model_validate(row.body).created_at
    await record(
        c,
        row.run_id,
        "approval.received",
        approval=row.id,
        action=row.body["action_id"],
        status=decision.status,
        wait_ms=max(0, round((now() - created).total_seconds() * 1000)),
    )


async def external(c, run, value):
    from devpilot.integrations import ExternalDecision

    event = ExternalDecision.model_validate(value)
    row = await get(c, approvals, event.decision.request_id, True)
    if (
        not row
        or row.run_id != run.id
        or row.external_ref != event.reference
        or row.digest != event.digest
        or row.submission != "submitted"
    ):
        raise ValueError("Approval mismatch")
    if row.status == "expired" or run.virtual_now >= row.expires_at:
        await update(c, approvals, row.id, status="expired")
        return
    await apply_decision(c, event.decision)


async def poll_pending(gateway):
    """Poll one submitted request per cycle, oldest check first. Never submit here."""
    import asyncio

    from sqlalchemy import func, select

    from devpilot.control.kill_switch import active, state
    from devpilot.integrations import ExternalDecision
    from devpilot.persistence.models import audit, sessions

    binding = gateway.bindings.operations.get("approval_status")
    if not binding or binding.tool != "teamchat_get_approval":
        return
    async with gateway.db.begin() as c:
        ctrl = await state(c, False)
        if ctrl.stopped or not ctrl.active:
            return
        run = await get(c, sessions, ctrl.active)
        if not run.tools or binding.tool not in run.tools:
            return
        last_check = (
            select(func.max(audit.c.created_at))
            .where(
                audit.c.kind == "approval.poll",
                audit.c.run_id == run.id,
                audit.c.body["approval"].astext == approvals.c.id,
            )
            .scalar_subquery()
        )
        row = (
            (
                await c.execute(
                    select(approvals)
                    .where(
                        approvals.c.run_id == run.id,
                        approvals.c.status == "pending",
                        approvals.c.submission == "submitted",
                        approvals.c.external_ref.is_not(None),
                        approvals.c.expires_at > run.virtual_now,
                    )
                    .order_by(last_check.asc().nulls_first(), approvals.c.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return
        await record(c, run.id, "approval.poll", approval=row.id)
    try:
        async with asyncio.timeout(8):
            value = await gateway.bindings.call(
                run, gateway.cipher, "approval_status", row.external_ref, row.id
            )
        if value is None:
            return
        decision = ExternalDecision.model_validate(value)
        if (
            decision.decision.request_id != row.id
            or decision.reference != row.external_ref
            or decision.digest != row.digest
        ):
            raise ValueError("Unrelated approval")
        async with gateway.db.begin() as c:
            if not active(await state(c), run.id):
                return
            latest = await get(c, approvals, row.id, True)
            if latest.status == "pending":
                await external(c, await get(c, sessions, run.id), decision)
    except Exception as exc:  # noqa: BLE001 - Leave failed binding reads pending.
        async with gateway.db.begin() as c:
            await record(
                c,
                run.id,
                "approval.poll_failure",
                approval=row.id,
                error=type(exc).__name__,
            )
