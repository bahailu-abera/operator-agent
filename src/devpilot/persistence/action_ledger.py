from sqlalchemy.dialects.postgresql import insert

from devpilot.domain import now

from .models import actions
from .repositories import get, update


async def reserve(c, key, run, digest, body):
    stmt = (
        insert(actions)
        .values(
            id=key,
            run_id=run,
            digest=digest,
            status="reserved",
            body=body,
            created_at=now(),
        )
        .on_conflict_do_nothing()
        .returning(actions.c.id)
    )
    if await c.scalar(stmt):
        return None
    row = await get(c, actions, key, True)
    if row.digest != digest:
        raise ValueError("Changed action under existing key")
    if row.status in ("reserved", "executing"):
        await update(c, actions, key, status="uncertain")
        return "uncertain"
    return row.status
