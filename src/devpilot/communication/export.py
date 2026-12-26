"""Read-only local diagnostics. No MCP connection or model invocation."""

import argparse
import asyncio
import json

from sqlalchemy import select

from devpilot.control.policy import digest
from devpilot.persistence.database import database
from devpilot.persistence.models import approvals, audit, events, sessions
from devpilot.settings import database_url

from .diagnostics import sanitize


async def export(c, run_id=None):
    if run_id is None:
        failures = await c.scalars(
            select(audit.c.body)
            .where(audit.c.kind == "relay.validation")
            .order_by(audit.c.created_at.desc())
            .limit(20)
        )
        return {"validation": sanitize(failures.all())}
    tools = await c.scalar(select(sessions.c.tools).where(sessions.c.id == run_id))

    def records(kind):
        return (
            select(audit.c.body)
            .where(audit.c.run_id == run_id, audit.c.kind == kind)
            .order_by(audit.c.created_at)
        )

    opened = await c.scalar(records("session.open"))
    if opened is None:
        raise SystemExit("Session not found")
    pending = await c.execute(
        select(approvals.c.id, approvals.c.submission, approvals.c.expires_at).where(
            approvals.c.run_id == run_id, approvals.c.status == "pending"
        )
    )
    unsupported = await c.scalars(
        select(events.c.id).where(
            events.c.run_id == run_id, events.c.status.in_(["ignored", "unsupported"])
        )
    )
    refs = {digest(run_id, event_id) for event_id in unsupported}
    shapes = (await c.scalars(records("event.shape"))).all()
    return sanitize(
        {
            "session": opened,
            "tools": tools,
            "events": shapes,
            "unsupported": sorted(
                {row["event"] for row in shapes if row.get("ref") in refs}
            ),
            "pending": [dict(row) for row in pending.mappings()],
        }
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", help="Accepted run ID. Omit for recent relay validation failures."
    )
    db = database(database_url())
    try:
        async with db.connect() as c:
            print(
                json.dumps(
                    await export(c, parser.parse_args().run), default=str, indent=2
                )
            )
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
