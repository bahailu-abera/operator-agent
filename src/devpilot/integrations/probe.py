"""Read-only practice probe. The CLI cannot call ask_person or any write tool."""

import argparse
import asyncio
import json
import re

from sqlalchemy import select

from devpilot.communication.diagnostics import private, sanitize
from devpilot.control.kill_switch import active, state
from devpilot.control.policy import digest
from devpilot.observability.audit import record
from devpilot.persistence.database import database
from devpilot.persistence.models import audit, sessions
from devpilot.persistence.repositories import get
from devpilot.settings import cipher, database_url

from .market_wire import READS, arguments


def redact(value, token):
    def clean(v):
        if isinstance(v, dict):
            return {
                k: clean(x)
                for k, x in v.items()
                if not private.search(k)
                and k.lower()
                not in {"email", "phone", "address", "body", "message", "inbound_url"}
            }
        if isinstance(v, list):
            return [clean(x) for x in v]
        if isinstance(v, str):
            v = re.sub(r"https?://\S+|\S+@\S+", "[redacted]", v)
            return re.sub(
                r"(?i)(?:secret|token|api[_-]?key|authorization)\s*[:=]\s*\S+",
                "[redacted]",
                v,
            )
        return v

    return clean(sanitize(value, token))


async def capture(market, run, key, tool, params, *, fresh=False):
    args = arguments(run, tool, params)
    if tool not in READS and tool != "ask_person":
        raise PermissionError("Not a discovery operation")
    identity = digest(run.id, run.body.get("refresh"), tool, args)
    cache = market.autonomous and not fresh
    async with market.db.connect() as c:
        if not active(await state(c, False), run.id):
            raise PermissionError("Inactive session")
        if not fresh:
            prior = await c.scalar(
                select(audit.c.body)
                .where(
                    audit.c.run_id == run.id,
                    audit.c.kind
                    == ("market.discovery.cache" if cache else "market.sample"),
                    audit.c.body["ref"].astext == identity,
                )
                .order_by(audit.c.created_at.desc())
                .limit(1)
            )
            if prior:
                if cache:
                    return json.loads(key.decrypt(prior["sealed"].encode()))
                return prior["sample"]
    value = await market.invoke(run, key, tool, args)
    token = key.decrypt(run.credential).decode()
    sample = redact(value, token)
    clean = sanitize(value, token) if market.autonomous else sample
    async with market.db.begin() as c:
        if not active(await state(c), run.id):
            raise PermissionError("Inactive session")
        await record(
            c,
            run.id,
            "market.sample",
            ref=identity,
            tool=tool,
            arguments=redact(args, token),
            sample=sample,
        )
        if cache:
            from devpilot.communication.world_client import WorldUnavailable

            from .market_results import result
            from .market_wire import Unverified

            try:
                result(clean)
            except (Unverified, WorldUnavailable, TypeError):
                # Keep the diagnostic sample but never replay error responses.
                pass
            else:
                await record(
                    c,
                    run.id,
                    "market.discovery.cache",
                    ref=identity,
                    sealed=key.encrypt(json.dumps(clean).encode()).decode(),
                )
    return clean


async def main():
    from .market import Market

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--tool", choices=sorted(READS))
    parser.add_argument("--args", default="{}")
    options = parser.parse_args()
    db = database(database_url())
    try:
        async with db.connect() as c:
            if not active(await state(c, False), options.run):
                raise SystemExit("No matching active session")
            run = await get(c, sessions, options.run)
        tools = (
            [options.tool]
            if options.tool
            else [
                "view",
                "policy_list",
                "crm_list_leads",
                "world_channel_list",
                "calendar_list_bookings",
                "world_channel_metrics",
            ]
        )
        for tool in tools:
            value = await capture(
                Market(db), run, cipher(), tool, json.loads(options.args), fresh=True
            )
            print(json.dumps({"tool": tool, "sample": value}, ensure_ascii=True))
    except Exception as exc:  # noqa: BLE001 - suppress provider details at the CLI boundary
        raise SystemExit(f"Probe failed ({type(exc).__name__})") from None
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
