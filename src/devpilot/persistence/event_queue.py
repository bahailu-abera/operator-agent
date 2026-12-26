from devpilot.communication.operator_contract import Receipt
from devpilot.domain.events import Event
from devpilot.runtime.event_router import ROUTES

from .models import events


async def enqueue(c, run_id, input):
    known = input.kind in ROUTES
    e = Event(
        id=input.event_id,
        run_id=run_id,
        kind=input.kind,
        payload=input.payload,
        virtual_now=input.virtual_now,
        status="queued" if known else "ignored",
    )
    await c.execute(
        events.insert().values(
            id=e.id,
            run_id=e.run_id,
            kind=e.kind,
            body=e.payload,
            status=e.status,
            virtual_now=e.virtual_now,
            created_at=e.created_at,
        )
    )
    return Receipt(
        event_id=e.id,
        status="deferred" if known else "ignored",
        summary="Event durably queued for asynchronous routing."
        if known
        else "Unknown event kind.",
    ).model_dump()
