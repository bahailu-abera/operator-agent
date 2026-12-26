import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from devpilot.control.kill_switch import active, state
from devpilot.domain import now
from devpilot.observability.audit import record
from devpilot.observability.console import correlate, emit, failure, operation
from devpilot.persistence.models import sessions
from devpilot.persistence.repositories import get, update

from .diagnostics import sanitize
from .relay import ToolError, decode


class WorldUnavailable(RuntimeError):
    pass


class AmbiguousOutcome(WorldUnavailable):
    pass


def approved_hostname(url, allowed_hosts):
    """Check the same origin at session admission and before world access."""
    try:
        parsed = httpx.URL(url)
        host = parsed.host
    except (httpx.InvalidURL, ValueError):
        raise WorldUnavailable("Invalid world URL") from None
    if (
        parsed.scheme != "https"
        or not host
        or host not in {h.strip().lower() for h in allowed_hosts}
        or parsed.userinfo
        or parsed.port not in (None, 443)
        or any(char.isspace() for char in url)
        or "\\" in url
    ):
        raise WorldUnavailable("Untrusted world origin")
    return host


class WorldClient:
    def __init__(self, url, token, expires_at, *, allowed_hosts, transport=None):
        approved_hostname(url, allowed_hosts)
        self.url, self._token, self.expires_at = url, token, expires_at
        self.tools = {}
        self.transport = transport

    def check(self):
        if now() >= self.expires_at:
            raise WorldUnavailable("Credential expired")

    @asynccontextmanager
    async def connect(self):
        self.check()

        async def before(request):
            self.check()

        async with (
            httpx.AsyncClient(
                headers={"Authorization": "Bearer " + self._token},
                timeout=25,
                transport=self.transport,
                follow_redirects=False,
                trust_env=False,
                event_hooks={"request": [before]},
            ) as http,
            streamable_http_client(self.url, http_client=http) as streams,
            ClientSession(*streams[:2]) as session,
        ):
            with operation("world.initialize"):
                await session.initialize()
            yield session

    async def discover(self):
        self.tools = {}
        stage = "connect"
        emit("world.discovery.start")
        try:
            async with asyncio.timeout(20), self.connect() as session:
                cursor = None
                found = {}
                for index in range(100):
                    stage = "tools/list"
                    emit("world.discovery.page", page=index + 1)
                    page = await session.list_tools(cursor=cursor)
                    stage = "decode"
                    for tool in page.tools:
                        found[tool.name] = tool.model_dump(
                            mode="json",
                            by_alias=True,
                            exclude_none=True,
                            include={
                                "name",
                                "description",
                                "inputSchema",
                                "outputSchema",
                                "annotations",
                            },
                        )
                    cursor = page.nextCursor
                    if not cursor:
                        emit("world.discovery.complete", count=len(found))
                        self.tools = found
                        return found
                raise WorldUnavailable("Too many pages")
        except Exception as exc:  # noqa: BLE001 - Do not propagate sensitive MCP errors.
            failure("world.discovery.failed", exc, stage=stage)
            raise WorldUnavailable("Discovery failed") from None

    @staticmethod
    def validate(schema, value):
        # Never resolve network references supplied by a discovered schema.
        from referencing import Registry

        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, registry=Registry()).validate(value)

    async def _invoke(self, name, args, *, bindings):
        if name not in self.tools or name not in bindings:
            raise PermissionError("Unbound operation")
        self.validate(self.tools[name]["inputSchema"], args)
        sent = False
        try:
            async with asyncio.timeout(25), self.connect() as session:
                sent = True
                response = await session.call_tool(name, arguments=args)
            result = decode(response)
            if "outputSchema" in self.tools[name]:
                self.validate(self.tools[name]["outputSchema"], result)
            return result
        except ToolError:
            raise
        except Exception:  # noqa: BLE001 - Do not propagate sensitive MCP errors.
            if sent:
                raise AmbiguousOutcome("Receipt unknown") from None
            raise WorldUnavailable("Connection failed") from None


async def discover_pending(db, cipher):
    async with db.connect() as c:
        ctrl = await state(c, False)
        if ctrl.stopped or not ctrl.active:
            return
        run = await get(c, sessions, ctrl.active)
        if run.tools is not None:
            return
        world = run.body["world"]
        expires = datetime.fromisoformat(world["expires_at"])
        if not os.getenv("WORLD_HOSTS") or expires <= now() or not run.credential:
            return
        client = WorldClient(
            world["mcp_url"],
            cipher.decrypt(run.credential).decode(),
            expires,
            allowed_hosts=os.getenv("WORLD_HOSTS", "").split(","),
        )
    with correlate(run_id=run.id):
        tools = await client.discover()
    async with db.begin() as c:
        if active(await state(c), run.id):
            safe = sanitize(tools, client._token)
            await update(c, sessions, run.id, tools=safe)
            await record(c, run.id, "world.discovery", tools=safe)
