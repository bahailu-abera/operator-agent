"""Exercise streamable HTTP entirely inside the test process."""

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from devpilot.communication.operator_server import describe
from devpilot.main import create_app


async def test_mcp_contract(db, monkeypatch, synthetic_start):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("TOKEN_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("WORLD_HOSTS", "")
    monkeypatch.setenv("PUBLIC_ENDPOINT", "false")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http,
        streamable_http_client("http://localhost/mcp", http_client=http) as streams,
        ClientSession(*streams[:2]) as session,
    ):
        await session.initialize()
        result = await session.call_tool("describe", arguments={})
        assert result.structuredContent == describe()
        assert (
            await session.call_tool("status", arguments={})
        ).structuredContent == {"state": "idle"}
        response = await session.call_tool(
            "start_session", arguments=synthetic_start
        )
        assert not response.isError
        assert response.structuredContent == {
            "accepted": False,
            "message": "Invalid or incomplete world credentials",
        }
