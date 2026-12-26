from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from devpilot.control.policy import digest
from devpilot.observability.audit import record
from devpilot.observability.console import emit
from devpilot.persistence.models import events, jobs, prospects

from .event_router import ROUTES


async def dispatch(c, run, bindings=None):
    rows = (
        await c.execute(
            select(events)
            .where(events.c.run_id == run.id, events.c.status == "queued")
            .order_by(events.c.created_at)
            .limit(25)
            .with_for_update(skip_locked=True)
        )
    ).mappings()
    for row in rows:

        async def schedule(agent, objective, subject=None, period=None, row=row):
            emit(
                "event.routed",
                run_id=run.id,
                event_id=row.id,
                kind=row.kind,
                agent_id=agent,
            )
            identity = digest(run.id, period or row.id, agent, subject, objective)
            await c.execute(
                insert(jobs)
                .values(
                    id=identity,
                    run_id=run.id,
                    due_at=row.virtual_now,
                    status="scheduled",
                    body={
                        "agent": agent,
                        "subject": subject,
                        "objective": objective,
                        "event_id": row.id,
                    },
                )
                .on_conflict_do_nothing()
            )

        status = "handled"
        if row.kind == "tick":
            # Clock advancement is independent of optional market-specific tick data.
            if bindings and "tick" in bindings:
                try:
                    async with c.begin_nested():
                        await bindings["tick"](c, run, row)
                except Exception as exc:  # noqa: BLE001 - Isolate untrusted event handlers.
                    status = "unsupported"
                    await record(
                        c,
                        run.id,
                        "event.invalid",
                        event_id=row.id,
                        error=type(exc).__name__,
                    )
            day = row.virtual_now.date()
            await schedule(
                "lead",
                "Review pipeline, forecast calls and prioritize tasks",
                period=str(day),
            )
            if day.weekday() == 4:
                await schedule(
                    "lead", "Report weekly outcomes to owner", period=str(day)
                )
            for subject in await c.scalars(
                select(prospects.c.subject).where(
                    prospects.c.run_id == run.id,
                    prospects.c.status.in_(
                        ["delivery_in_progress", "delivery_uncertain"]
                    ),
                )
            ):
                await schedule("delivery", "Review order status", subject, str(day))
        elif bindings and row.kind in bindings:
            try:
                async with c.begin_nested():
                    value = await bindings[row.kind](c, run, row)
                    if row.kind == "owner.changed":
                        from devpilot.business.products import Business, publish

                        await publish(c, run.id, Business.model_validate(value), row.id)
                    elif row.kind == "approval.decided":
                        from devpilot.control.approvals import external

                        await external(c, run, value)
                    elif value and ROUTES[row.kind]:
                        await schedule(ROUTES[row.kind], row.kind, value)
            except Exception as exc:  # noqa: BLE001 - Isolate untrusted event handlers.
                from pydantic import ValidationError
                if isinstance(exc, ValidationError):
                    from devpilot.integrations.market_discovery import validation_failure
                    validation_failure(exc, row.kind, run.id)
                status = "unsupported"
                await record(
                    c,
                    run.id,
                    "event.invalid",
                    event_id=row.id,
                    error=type(exc).__name__,
                )
        else:
            status = "unsupported"
            await record(
                c, run.id, "event.unsupported", event_id=row.id, agent=ROUTES[row.kind]
            )
        await c.execute(events.update().where(events.c.run_id == run.id, events.c.id == row.id).values(status=status))
        await record(c, run.id, "event." + status, event_id=row.id, operation=row.kind)
