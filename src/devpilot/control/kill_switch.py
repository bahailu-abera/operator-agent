from devpilot.persistence.models import system
from devpilot.persistence.repositories import get


async def state(c, lock=True):
    row = await get(c, system, "operator", lock)
    if not row:
        raise RuntimeError("Missing control state")
    return row


def active(row, run_id):
    return not row.stopped and row.active == run_id
