from devpilot.communication.operator_contract import wire_response
from devpilot.domain import now

from .models import requests
from .repositories import get


async def once(c, operation, key, handler, run_id=None):
    # Caller holds the singleton state row through work and response commit.
    if operation in {"deliver", "stop"}:
        if not run_id:
            raise ValueError("Missing request scope")
        identity = f"v2:{operation}:{len(run_id)}:{run_id}{key}"
    else:
        identity = operation + ":" + key
    existing = await get(c, requests, identity)
    if run_id:
        from devpilot.observability.audit import record

        await record(
            c,
            run_id,
            "request.duplicate" if existing else "request.received",
            operation=operation,
            request=key,
        )
    if existing:
        return wire_response(existing.response)
    result = wire_response(await handler())
    await c.execute(
        requests.insert().values(
            id=identity, operation=operation, response=result, created_at=now()
        )
    )
    return result
