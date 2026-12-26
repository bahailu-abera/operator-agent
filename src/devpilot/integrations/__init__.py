"""Only application code installs reviewed mappings. No wire names are defaults."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime

from devpilot.business.products import Business
from devpilot.communication.world_client import WorldClient
from devpilot.domain import ID, Contract
from devpilot.domain.approvals import ApprovalDecision
from devpilot.observability.console import operation as trace_operation

Operation = Literal[
    "business",
    "directory",
    "information",
    "read_mail",
    "send",
    "quote",
    "book",
    "calendar",
    "owner_question",
    "approval",
    "approval_status",
    "pipeline",
    "order",
    "monitor",
    "reconcile",
]


class ExternalRequest(Contract):
    reference: ID
    expires_at: AwareDatetime


class ExternalDecision(Contract):
    reference: ID
    digest: ID
    decision: ApprovalDecision


@dataclass(frozen=True)
class Binding:
    tool: str
    arguments: Callable  # internal value, stable intent ID -> reviewed parameters
    receipt: Callable  # successful MCP value -> domain receipt or raise


@dataclass
class Bindings:
    operations: dict[Operation, Binding] = field(default_factory=dict)
    events: dict[
        Literal[
            "tick",
            "mail.received",
            "chat.message",
            "approval.decided",
            "owner.changed",
            "call.updated",
            "delivery.updated",
        ],
        Callable,
    ] = field(default_factory=dict)
    initialize: Callable | None = None  # validated Start -> Business

    def business(self, start, root):
        return (
            Business.model_validate(self.initialize(start))
            if self.initialize
            else Business.load(root)
        )

    async def refresh_business(self, c, run, cipher, source):
        """Explicit trusted read for an authenticated owner brief or registry update."""
        from devpilot.business.products import publish

        value = await self.call(
            run, cipher, "business", run.body.get("owner_brief_id"), source
        )
        await publish(c, run.id, Business.model_validate(value), source)

    async def call(self, run, cipher, operation, value, key):
        binding = self.operations.get(operation)
        if not binding or not run.tools or binding.tool not in run.tools:
            raise PermissionError("Unbound operation")
        world = run.body["world"]
        client = WorldClient(
            world["mcp_url"],
            cipher.decrypt(run.credential).decode(),
            datetime.fromisoformat(world["expires_at"]),
            allowed_hosts=os.getenv("WORLD_HOSTS", "").split(","),
        )
        client.tools = run.tools
        with trace_operation(
            "world.tool",
            run_id=run.id,
            action_id=key,
            operation=operation,
            tool=binding.tool,
        ):
            result = await client._invoke(
                binding.tool, binding.arguments(value, key), bindings={binding.tool}
            )
            return binding.receipt(result)
