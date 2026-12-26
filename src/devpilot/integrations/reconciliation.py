"""Durable, read-only follow-up of a specific ambiguous business write."""

from datetime import timedelta

from pydantic import TypeAdapter
from sqlalchemy import DateTime, select
from sqlalchemy.dialects.postgresql import insert

from devpilot.business.consent import eligible
from devpilot.business.products import Business
from devpilot.control.policy import digest
from devpilot.domain import ID, now
from devpilot.domain.actions import ActionProposal
from devpilot.domain.tasks import Task
from devpilot.observability.audit import record
from devpilot.persistence.models import actions
from devpilot.persistence.repositories import get, update

from .factory import DeliveryReceipt
from .market_wire import check_order


async def schedule(c, run, task, key, proposal, identity):
    contact = run.body.get("market", {}).get("contacts", {}).get(task.subject)
    if not contact:
        return
    if proposal.kind in {"send", "quote"}:
        tool = "world_channel_send"
    elif proposal.kind == "book":
        tool = "calendar_book_call"
        identity = digest(contact["lead_id"], contact["requested_slot"])
    elif proposal.kind == "order":
        tool = "crm_submit_delivery_order"
        identity = digest(run.id, contact["lead_id"], proposal.signed_scope)
    else:
        return
    wire = digest(run.id, tool, identity)
    row = await get(c, actions, wire)
    if (
        not row
        or row.run_id != run.id
        or row.status not in {"market_sending", "market_uncertain", "market_confirmed"}
    ):
        return
    body = {
        "parent": key,
        "wire": wire,
        "task": task.model_dump(mode="json"),
        "attempts": 0,
        "due": now().isoformat(),
    }
    created = await c.scalar(
        insert(actions)
        .returning(actions.c.id)
        .values(
            id=digest("lookup", run.id, key),
            run_id=run.id,
            body=body,
            digest=digest(key, wire),
            created_at=now(),
            status="lookup_due",
        )
        .on_conflict_do_nothing()
    )
    if created:
        await record(c, run.id, "action.lookup_scheduled", task=task.id, action=key)
    return True


async def lookup_one(c, gateway, run):
    job = (
        (
            await c.execute(
                select(actions)
                .where(
                    actions.c.run_id == run.id,
                    actions.c.status == "lookup_due",
                    actions.c.body["due"].astext.cast(DateTime(timezone=True)) <= now(),
                )
                .order_by(actions.c.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        )
        .mappings()
        .first()
    )
    if not job:
        return
    body = job.body
    parent = await get(c, actions, body["parent"], True)
    wire = await get(c, actions, body["wire"], True)
    task = Task.model_validate(body["task"])
    if (
        not parent
        or not wire
        or parent.run_id != run.id
        or wire.run_id != run.id
        or task.run_id != run.id
        or parent.status != "uncertain"
    ):
        await update(c, actions, job.id, status="lookup_closed")
        return
    tool, args = wire.body["tool"], wire.body["arguments"]
    try:
        if (
            wire.id != args["idempotency_key"]
            or digest(run.id, tool, wire.body["identity"]) != wire.id
        ):
            raise ValueError("Wrong intent")
        adapter = TypeAdapter(
            DeliveryReceipt if tool == "crm_submit_delivery_order" else ID
        )
        value = (
            wire.body.get("receipt")
            if wire.status == "market_confirmed"
            else await gateway.bindings.reconcile_wire(run, gateway.cipher, tool, args)
        )
        receipt = adapter.validate_python(value, strict=True)
        check_order(tool, args, receipt)
    except Exception as exc:  # noqa: BLE001 - A lookup failure never authorizes a resend.
        attempt = body["attempts"] + 1
        await update(
            c,
            actions,
            job.id,
            status="lookup_due" if attempt < 4 else "lookup_quarantined",
            body=body
            | {
                "attempts": attempt,
                "due": (now() + timedelta(seconds=2**attempt)).isoformat(),
            },
        )
        await record(
            c,
            run.id,
            "action.lookup_pending",
            action=parent.id,
            error=type(exc).__name__,
            attempt=attempt,
        )
        return
    await update(
        c,
        actions,
        wire.id,
        status="market_confirmed",
        body=wire.body | {"receipt": adapter.dump_python(receipt, mode="json")},
    )
    proposal = ActionProposal.model_validate(parent.body)
    # Reconciliation records an existing effect. Never dispatch the proposal again.
    try:
        async with c.begin_nested():
            if (
                run.body.get("policy_hold")
                or proposal.revision != Business.model_validate(run.business).revision
            ):
                raise ValueError("Revision changed")
            if not await eligible(c, run.id, task.subject):
                raise ValueError("Contact suppressed")
            await gateway.project(c, run, task, parent.id, proposal, receipt)
    except (KeyError, ValueError):
        await record(c, run.id, "action.projection_review", action=parent.id)
    await update(c, actions, parent.id, status="completed")
    await update(c, actions, job.id, status="lookup_closed")
    await record(c, run.id, "action.reconciled", task=task.id, action=parent.id)
