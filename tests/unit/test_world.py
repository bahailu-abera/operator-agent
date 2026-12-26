from datetime import timedelta

import httpx
import pytest

from devpilot.communication.world_client import WorldClient, WorldUnavailable
from devpilot.domain import now


async def test_paginated_discovery():
    pages = []

    async def respond(r):
        import json

        assert r.headers["Authorization"] == "Bearer synthetic"
        body = json.loads(r.content)
        method = body["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": body["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        else:
            assert method == "tools/list"
            cursor = (body.get("params") or {}).get("cursor")
            pages.append(cursor)
            result = {
                "tools": [
                    {
                        "name": "fixture_b" if cursor else "fixture_a",
                        "inputSchema": {"type": "object"},
                    }
                ]
            }
            if not cursor:
                result["nextCursor"] = "next"
        return httpx.Response(
            200, json={"id": body["id"], "jsonrpc": "2.0", "result": result}
        )

    client = WorldClient(
        "https://world.invalid/mcp",
        "synthetic",
        now() + timedelta(minutes=1),
        allowed_hosts=["world.invalid"],
        transport=httpx.MockTransport(respond),
    )
    assert set(await client.discover()) == {"fixture_a", "fixture_b"}
    assert pages == [None, "next"]
    with pytest.raises(PermissionError):
        await client._invoke("fixture_a", {}, bindings=set())
    client.expires_at = now() - timedelta(seconds=1)
    with pytest.raises(WorldUnavailable):
        await client.discover()
