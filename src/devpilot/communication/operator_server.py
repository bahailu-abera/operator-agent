from functools import wraps
from typing import Any

from mcp.server.fastmcp import FastMCP
from pydantic import AwareDatetime, JsonValue

from .operator_contract import Delivery, Goal, Start, Stop, World, wire_response


def describe() -> dict[str, Any]:
    return dict(
        contract="operator", contract_version="1", name="DevPilot", version="0.1.0"
    )


def wire_tool(handler):
    @wraps(handler)
    async def wrapped(*args, **kwargs):
        return wire_response(await handler(*args, **kwargs))

    return wrapped


def server(operator):
    mcp = FastMCP("DevPilot", host="0.0.0.0", stateless_http=True, json_response=True)
    mcp.tool()(describe)

    @mcp.tool()
    @wire_tool
    async def start_session(
        run_id: str,
        client_name: str,
        brief: JsonValue,
        goal: Goal,
        world: World,
        virtual_now: AwareDatetime,
        owner_brief_id: str | None = None,
        products: JsonValue = None,
        deadline_at: AwareDatetime | None = None,
    ) -> dict[str, Any]:
        return await operator.start(
            Start(
                run_id=run_id,
                client_name=client_name,
                brief=brief,
                goal=goal,
                world=world,
                virtual_now=virtual_now,
                owner_brief_id=owner_brief_id,
                products=products,
                deadline_at=deadline_at,
            )
        )

    @mcp.tool()
    @wire_tool
    async def deliver(
        event_id: str,
        kind: str,
        virtual_now: AwareDatetime,
        payload: dict[str, JsonValue],
    ) -> dict[str, Any]:
        return await operator.deliver(
            Delivery(
                event_id=event_id, kind=kind, virtual_now=virtual_now, payload=payload
            )
        )

    @mcp.tool()
    @wire_tool
    async def status() -> dict[str, Any]:
        return await operator.status()

    @mcp.tool()
    @wire_tool
    async def stop(
        stop_id: str, reason: str, virtual_now: AwareDatetime
    ) -> dict[str, Any]:
        return await operator.stop(
            Stop(stop_id=stop_id, reason=reason, virtual_now=virtual_now)
        )

    return mcp
