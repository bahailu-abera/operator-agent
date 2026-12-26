"""Explicit local recovery only. Never exposed as an operator tool."""

import argparse
import asyncio

from devpilot.control.kill_switch import active, state
from devpilot.observability.audit import record
from devpilot.persistence.database import database
from devpilot.settings import database_url

from .session import close_active


async def close_run(db, run_id):
    async with asyncio.timeout(13), db.begin() as c:
        if not active(await state(c), run_id):
            raise ValueError("Requested run is not the active run")
        await close_active(c, run_id)
        await record(c, run_id, "session.admin_close", remote_end_confirmed=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--confirm-remote-ended", action="store_true", required=True)
    args = parser.parse_args()
    db = database(database_url())
    try:
        await close_run(db, args.run)
        print("Closed local session", args.run)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
